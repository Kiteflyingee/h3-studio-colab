import unittest


class PictureTests(unittest.TestCase):
    def test_lora_uses_fl2va_and_target_is_not_reordered(self):
        from studio.adapters.h3 import build_job
        refs = [{'kind': 'image', 'name': n, 'width': 100, 'height': 100} for n in ('target.png', 'reference.png')]
        graph = build_job({'id': 'a', 'type': 'image', 'prompt': 'Use @图片2 to edit @图片1.', 'seed': 9}, {'inputs': refs}, 'ph3-lora-int8')
        self.assertIn('fl2va_pruned', graph['iu']['inputs']['unet_name'])
        self.assertEqual(graph['ir1']['inputs']['image'], 'target.png')
        self.assertEqual(graph['ienc']['inputs']['prompt'], 'Use <Picture 2> to edit <Picture 1>.')
        self.assertIn('p-h3-image_text_encoder', graph['il']['inputs']['clip_name'])

    def test_standalone_has_no_lora(self):
        from studio.adapters.h3 import build_job
        g = build_job({'id': 'a', 'type': 'image', 'prompt': 'A cat.', 'seed': 4}, {}, 'ph3-standalone-w4a8')
        self.assertIn('p-h3-image_w4a8', g['iu']['inputs']['unet_name'])
        self.assertNotIn('ilo', g)

    def test_h3_image_t2i_uses_native_6step_conditioning_and_shared_encoder(self):
        from studio.adapters.h3 import build_job
        from studio.model_registry import required_components, select_profile
        job = {'id': 'img1', 'type': 'image', 'profile': 'h3-image-int8', 'prompt': 'A sunny classroom.', 'aspect': '1:1', 'size': '4K', 'seed': 7}
        self.assertEqual(select_profile(job), 'h3-image-int8')
        g = build_job(job, {}, 'h3-image-int8')
        self.assertEqual(g['iu']['inputs']['unet_name'], 'minimax_h3_image_pruned_int8_convrot.safetensors')
        self.assertEqual(g['il']['inputs']['clip_name'], 'qwen3vl_32b_minimax_h3_int8_convrot.safetensors')
        self.assertEqual(g['iv']['inputs']['vae_name'], 'minimax_h3_image_vae_fp16.safetensors')
        self.assertEqual(g['ienc']['class_type'], 'MiniMaxH3ImageConditioning')
        self.assertEqual(g['ienc']['inputs']['width'], 4096)
        self.assertEqual(g['ienc']['inputs']['height'], 4096)
        self.assertEqual(g['ineg']['class_type'], 'ConditioningZeroOut')
        self.assertEqual(g['isamp']['class_type'], 'KSampler')
        self.assertEqual(g['isamp']['inputs']['steps'], 6)
        self.assertEqual(g['isamp']['inputs']['cfg'], 1.0)
        self.assertEqual(g['isamp']['inputs']['sampler_name'], 'euler')
        self.assertEqual(g['isamp']['inputs']['scheduler'], 'simple')
        self.assertEqual(g['isamp']['inputs']['seed'], 7)
        self.assertNotIn('ilo', g)
        self.assertNotIn('ish', g)
        comps = required_components([job, {'type': 'video', 'mode': 'ref'}])
        encoders = [c['file'] for c in comps if 'qwen3vl_32b_minimax_h3_int8_convrot' in c['file']]
        self.assertEqual(len(encoders), 1)

    def test_h3_image_supports_16_refs_align_and_rejects_upsample_or_17_refs(self):
        import tempfile
        from pathlib import Path
        from studio.adapters.h3 import build_job
        from studio.manifest import validate_manifest
        refs = [{'kind': 'image', 'name': f'r{i}.png', 'width': 1024, 'height': 1024} for i in range(1, 17)]
        g = build_job(
            {'id': 'ed', 'type': 'image', 'profile': 'h3-image-int8', 'prompt': 'Edit @图片1 using @图片16.', 'size': '3K', 'steps': 8, 'align_to_first': True, 'seed': 3},
            {'inputs': refs},
            'h3-image-int8',
        )
        self.assertEqual(g['ienc']['inputs']['prompt'], 'Edit <Picture 1> using <Picture 16>.')
        self.assertEqual(g['ienc']['inputs']['width'], 3104)
        self.assertEqual(g['isamp']['inputs']['steps'], 8)
        self.assertEqual(g['ir16']['inputs']['image'], 'r16.png')
        self.assertEqual(g['ienc']['inputs']['images.image_16'], ['ir16', 0])
        self.assertEqual(g['align']['class_type'], 'QwenEditAlignComposite')
        self.assertEqual(g['isave']['inputs']['images'], ['align', 0])
        with self.assertRaises(ValueError):
            build_job({'id': 'ed', 'type': 'image', 'profile': 'h3-image-int8', 'prompt': 'x'}, {'inputs': refs + [refs[0]]}, 'h3-image-int8')
        with self.assertRaises(ValueError):
            build_job({'id': 'ed', 'type': 'image', 'profile': 'h3-image-int8', 'prompt': 'x', 'upsample': True}, {}, 'h3-image-int8')
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'a.png'
            p.write_bytes(b'x')
            self.assertEqual(validate_manifest({'jobs': [{'id': 'x', 'type': 'image', 'profile': 'h3-image-int8', 'prompt': 'p', 'inputs': ['a.png'] * 16}]}, tmp), [])
            self.assertTrue(validate_manifest({'jobs': [{'id': 'x', 'type': 'image', 'profile': 'h3-image-int8', 'prompt': 'p', 'inputs': ['a.png'] * 17}]}, tmp))


