"""Tests for original MIT offline 360° camera projection & multi-actor staging."""
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio import camera_stage as cs
from studio.contracts import ExecutionContext
from studio.executor import execute_manifest, gpu_jobs
from studio.manifest import validate_manifest
from studio.model_registry import required_components, select_profile


def _make_directional_pano(width=512, height=256):
    """Build equirectangular panorama with distinct RGB colors per cardinal direction."""
    img = Image.new('RGB', (width, height), (30, 30, 30))
    px = img.load()
    for y in range(height):
        v = (y + 0.5) / height
        lat = (0.5 - v) * math.pi
        for x in range(width):
            u = (x + 0.5) / width
            lon = (u - 0.5) * 2.0 * math.pi
            if lat > math.radians(65):
                px[x, y] = (240, 240, 240)  # zenith white
            elif lat < math.radians(-65):
                px[x, y] = (20, 20, 20)  # nadir dark
            elif abs(lon) < math.radians(25):
                px[x, y] = (220, 40, 40)  # front +Z red
            elif abs(lon - math.pi * 0.5) < math.radians(25):
                px[x, y] = (40, 210, 60)  # right +X green
            elif abs(lon + math.pi * 0.5) < math.radians(25):
                px[x, y] = (40, 90, 230)  # left -X blue
            elif abs(abs(lon) - math.pi) < math.radians(25):
                px[x, y] = (235, 200, 30)  # back -Z yellow (crosses ±180° seam)
    return img


class CameraStageTests(unittest.TestCase):
    def test_camera_basis_orthonormal_and_point_roundtrip(self):
        for yaw, pitch, roll in ((0, 0, 0), (37, -18, 12), (180, 45, -25), (-125, -70, 8)):
            fwd, right, up = cs.camera_basis(yaw, pitch, roll)
            for v in (fwd, right, up):
                self.assertAlmostEqual(sum(c * c for c in v), 1.0, places=9)
            self.assertAlmostEqual(sum(a * b for a, b in zip(fwd, right)), 0.0, places=9)
            self.assertAlmostEqual(sum(a * b for a, b in zip(fwd, up)), 0.0, places=9)
            self.assertAlmostEqual(sum(a * b for a, b in zip(right, up)), 0.0, places=9)

            w, h = 576, 1024
            hw, hh = cs.half_extents(w, h, 60.0, 'vertical')
            cam_pos = (0.0, 1.55, 0.0)
            target = (cam_pos[0] + fwd[0] * 3.0 + right[0] * 0.4 - up[0] * 0.3,
                      cam_pos[1] + fwd[1] * 3.0 + right[1] * 0.4 - up[1] * 0.3,
                      cam_pos[2] + fwd[2] * 3.0 + right[2] * 0.4 - up[2] * 0.3)
            px, py, cz = cs.project_point(target, cam_pos, (fwd, right, up), hw, hh, w, h)
            self.assertAlmostEqual(cz, 3.0, places=6)
            nx = (px / w * 2.0 - 1.0) * hw
            ny = (1.0 - py / h * 2.0) * hh
            self.assertAlmostEqual(nx, 0.4 / 3.0, places=6)
            self.assertAlmostEqual(ny, -0.3 / 3.0, places=6)

    def test_projection_directions_seam_wrap_and_poles(self):
        pano = _make_directional_pano(512, 256)
        w, h = 160, 256
        cx, cy = w // 2, h // 2
        checks = (
            (0.0, 0.0, (220, 40, 40)),      # +Z red
            (90.0, 0.0, (40, 210, 60)),     # +X green
            (-90.0, 0.0, (40, 90, 230)),    # -X blue
            (180.0, 0.0, (235, 200, 30)),   # -Z yellow across ±180° wrap seam
            (0.0, 88.0, (240, 240, 240)),   # zenith white (pole exact sampling)
            (0.0, -88.0, (20, 20, 20)),     # nadir dark (pole exact sampling)
        )
        for yaw, pitch, expected in checks:
            out = cs.project_equirectangular(pano, w, h, yaw=yaw, pitch=pitch, roll=0.0, fov=50.0)
            self.assertEqual(out.size, (w, h))
            got = out.getpixel((cx, cy))
            for g, e in zip(got, expected):
                self.assertLess(abs(g - e), 15, f'yaw={yaw}, pitch={pitch}: got {got}, expected {expected}')
            if yaw == 180.0:
                # Verify pixels immediately left and right of the seam are also clean yellow
                for dx in (-8, -1, 0, 1, 8):
                    g2 = out.getpixel((cx + dx, cy))
                    self.assertGreater(g2[0], 190)
                    self.assertGreater(g2[1], 160)
                    self.assertLess(g2[2], 60)

    def test_actor_handedness_all_poses_and_behind_camera_clipping(self):
        self.assertGreaterEqual(len(cs.POSE_PRESETS), 15)
        for pose_name, joints in cs.POSE_PRESETS.items():
            self.assertEqual(set(joints.keys()), set(cs.JOINT_NAMES), f'pose {pose_name} missing joints')
            world = cs.actor_world_joints({'x': 0.0, 'y': 0.0, 'z': 2.5, 'yaw': 180.0, 'height': 1.75, 'pose': pose_name})
            self.assertEqual(set(world.keys()), set(cs.JOINT_NAMES))

        # Actor facing camera (yaw=180°): actor's right shoulder must appear on screen LEFT (px < cx)
        facing = cs.actor_world_joints({'x': 0.0, 'y': 0.0, 'z': 2.5, 'yaw': 180.0, 'height': 1.8, 'pose': 'stand'})
        basis = cs.camera_basis(0, 0, 0)
        hw, hh = cs.half_extents(576, 1024, 60.0)
        rx, _, _ = cs.project_point(facing['r_shoulder'], (0, 1.55, 0), basis, hw, hh, 576, 1024)
        lx, _, _ = cs.project_point(facing['l_shoulder'], (0, 1.55, 0), basis, hw, hh, 576, 1024)
        self.assertLess(rx, 288.0)
        self.assertGreater(lx, 288.0)

        # Positive head_yaw turns actor's nose toward actor's own right (when yaw=0 -> +X)
        turned = cs.actor_world_joints({'x': 0, 'y': 0, 'z': 2.0, 'yaw': 0.0, 'head_yaw': 35.0, 'height': 1.7})
        self.assertGreater(turned['nose'][0], 0.02)

        # Behind-camera clipping returns None instead of throwing/exploding
        self.assertIsNone(cs.project_segment((0, 1, -2), (0, 1, -1), (0, 1.55, 0), basis, hw, hh, 576, 1024))
        clipped = cs.project_segment((0, 1.55, -1.0), (0, 1.55, 2.0), (0, 1.55, 0), basis, hw, hh, 576, 1024)
        self.assertIsNotNone(clipped)

    def test_manifest_validation_executor_and_zero_gpu_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pano_path = root / 'room_360.png'
            _make_directional_pano(256, 128).save(pano_path)
            char_path = root / 'lead_a.png'
            Image.new('RGB', (64, 64), (120, 140, 180)).save(char_path)

            manifest = {
                'jobs': [
                    {
                        'id': 'cam01_empty',
                        'type': 'camera_project',
                        'panorama': 'room_360.png',
                        'yaw': 0,
                        'pitch': 0,
                        'fov': 60,
                        'aspect': '9:16',
                        'size': '1K',
                    },
                    {
                        'id': 'cam02_duo',
                        'type': 'camera_project',
                        'panorama': 'room_360.png',
                        'yaw': 15,
                        'pitch': -4,
                        'roll': 3,
                        'fov': 58,
                        'aspect': '9:16',
                        'width': 288,
                        'height': 512,
                        'skeleton_style': 'hybrid',
                        'show_grid': True,
                        'actors': [
                            {'id': 'A', 'name': '陆沉', 'color': '#38bdf8', 'x': -0.4, 'y': 0, 'z': 2.5, 'yaw': 155, 'height': 1.78, 'pose': 'stand_talk'},
                            {'id': 'B', 'name': '苏晚', 'color': '#fb7185', 'x': 0.5, 'y': 0, 'z': 2.2, 'yaw': -140, 'height': 1.66, 'pose': 'arms_crossed'},
                            {'id': 'C', 'name': '背后路人', 'x': 0.0, 'y': 0, 'z': -2.0, 'yaw': 0, 'height': 1.70, 'pose': 'walk'},
                        ],
                    },
                    {
                        'id': 'shot02_ff',
                        'type': 'image',
                        'profile': 'h3-image-int8',
                        'aspect': '9:16',
                        'size': '1K',
                        'inputs': ['@cam02_duo', 'lead_a.png'],
                        'prompt': 'Keep layout from @图片1 and replace blue mannequin A with @图片2.',
                    },
                ]
            }
            self.assertEqual(validate_manifest(manifest, root), [])
            cam_jobs = manifest['jobs'][:2]
            self.assertEqual(select_profile(cam_jobs[0]), 'media-only')
            self.assertEqual(required_components(cam_jobs), [])
            self.assertEqual(gpu_jobs(cam_jobs), [])
            self.assertEqual([j['id'] for j in gpu_jobs(manifest['jobs'])], ['shot02_ff'])

            mpath = root / 'manifest.json'
            mpath.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
            out_dir = root / 'out'
            ctx = ExecutionContext(root, out_dir, None, 'local', None, allow_unverified=False)
            report = execute_manifest(mpath, ctx, only={'cam01_empty', 'cam02_duo'})

            r1 = report['jobs']['cam01_empty']
            self.assertEqual(r1['status'], 'done')
            self.assertEqual(len(r1['artifacts']), 1)
            self.assertEqual(r1['artifacts'][0]['metadata']['role'], 'plate')
            self.assertEqual((r1['artifacts'][0]['metadata']['width'], r1['artifacts'][0]['metadata']['height']), (576, 1024))

            r2 = report['jobs']['cam02_duo']
            self.assertEqual(r2['status'], 'done')
            roles = [a['metadata']['role'] for a in r2['artifacts']]
            self.assertEqual(roles, ['plate', 'pose', 'composite'])
            self.assertTrue(r2['file'].endswith('cam02_duo_composite.png'))
            # Resume skips unchanged CPU projection via deterministic fingerprint
            report2 = execute_manifest(mpath, ctx, resume=True, only={'cam01_empty', 'cam02_duo'})
            self.assertEqual(report2['jobs']['cam02_duo']['status'], 'skipped')

    def test_invalid_camera_job_fields_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pano = root / 'p.png'
            Image.new('RGB', (64, 32)).save(pano)
            bad = {
                'jobs': [{
                    'id': 'bad_cam',
                    'type': 'camera_project',
                    'panorama': 'p.png',
                    'pitch': 95,
                    'fov': 170,
                    'cam_height': -1,
                    'skeleton_style': 'wire',
                    'actors': [{'pose': 'unknown_pose', 'height': 9.0}],
                }]
            }
            errs = validate_manifest(bad, root)
            joined = '\n'.join(errs)
            self.assertIn('pitch', joined)
            self.assertIn('fov', joined)
            self.assertIn('cam_height', joined)
            self.assertIn('skeleton_style', joined)
            self.assertIn('unknown_pose', joined)
            self.assertIn('height', joined)

    def test_scene_stage_cli_and_offline_html_has_no_external_urls(self):
        html_tpl = (ROOT / 'studio/scene_stage.html').read_text(encoding='utf-8')
        self.assertNotIn('http://', html_tpl)
        self.assertNotIn('https://', html_tpl)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'demo_stage'
            proc = subprocess.run(
                [sys.executable, str(ROOT / 'scripts/h3studio.py'), 'scene-stage', '-o', str(out_dir), '--aspect', '9:16', '--size', '1K', '--render'],
                capture_output=True, text=True, check=True,
            )
            self.assertIn('已渲染 4 个机位', proc.stdout)
            html_text = (out_dir / 'stage.html').read_text(encoding='utf-8')
            self.assertIn('data:image/jpeg;base64,', html_text)
            self.assertNotIn('__STAGE_PAYLOAD__', html_text)
            self.assertTrue((out_dir / 'out/CAM01_wide_composite.png').is_file())
            self.assertTrue((out_dir / 'out/CAM03_reverse_pose.png').is_file())
            self.assertTrue((out_dir / 'out/CAM03_reverse_plate.png').is_file())

            # Reload exported scene.json with prompt + h3-image-int8 chaining
            scene_obj = json.loads((out_dir / 'scene.json').read_text(encoding='utf-8'))
            scene_obj['title'] = 'Test </script> Safe'
            scene_obj['cameras'][0]['prompt'] = 'Keep room from @图片1.'
            edited = out_dir / 'edited_scene.json'
            edited.write_text(json.dumps(scene_obj, ensure_ascii=False), encoding='utf-8')
            out2 = Path(tmp) / 'recompiled'
            written = cs.write_scene_stage(edited, out2, image_profile='h3-image-int8', embed_pano=False)
            self.assertNotIn('Test </script>', written['html'].read_text(encoding='utf-8'))
            manifest2 = json.loads(written['manifest'].read_text(encoding='utf-8'))
            img_jobs = [j for j in manifest2['jobs'] if j['type'] == 'image']
            self.assertEqual(len(img_jobs), 1)
            self.assertEqual(img_jobs[0]['profile'], 'h3-image-int8')
            self.assertEqual(img_jobs[0]['inputs'], ['@CAM01_wide'])
            self.assertEqual(img_jobs[0]['steps'], 6)


if __name__ == '__main__':
    unittest.main()
