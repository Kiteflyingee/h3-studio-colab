"""原创 MIT 离线 360° 全景机位切片、多人 3D 骨骼占位渲染与交互式舞台编译（零 GPU / 零云端依赖）。

坐标系约定（与 studio/scene_stage.html WebGL 着色器逐像素一致）：
- Y-up 电影空间坐标，单位为米；相机位于 (0, cam_height, 0)，地面 y = 0。
- +Z 为正前方（全景图水平中心 u = 0.5，yaw = 0°），+X 为右方（yaw = +90°，u = 0.75），+Y 为上方（pitch = +90°，v = 0.0）。
- 旋转顺序为内旋 Y(yaw) -> X(pitch) -> Z(roll)：+yaw 向右摇，+pitch 向上仰，+roll 顺时针荷兰角倾斜。
- 角色局部坐标：身高 = 1.0、脚底 y = 0.0，自身正前方 +z、自身右侧 +x、自身左侧 -x。
"""
from __future__ import annotations

import base64
import io
import json
import math
from pathlib import Path
from typing import Any

from . import geometry as G

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(__file__).with_name('scene_stage.html')

DEFAULT_CAM_HEIGHT = 1.55
DEFAULT_FOV = 60.0
MIN_FOV = 10.0
MAX_FOV = 130.0
MAX_PITCH = 89.5
NEAR_Z = 0.05

FOV_AXES = ('vertical', 'horizontal')
PRIMARY_MODES = ('auto', 'plate', 'pose', 'composite')
SKELETON_STYLES = ('mannequin', 'openpose', 'hybrid')

ACTOR_PALETTE = (
    '#38bdf8',
    '#fb7185',
    '#4ade80',
    '#facc15',
    '#c084fc',
    '#fb923c',
    '#2dd4bf',
    '#f472b6',
)

# 18 点人体拓扑（与常用 OpenPose BODY-18 连线兼容）
JOINT_NAMES = (
    'nose', 'neck',
    'r_shoulder', 'r_elbow', 'r_wrist',
    'l_shoulder', 'l_elbow', 'l_wrist',
    'r_hip', 'r_knee', 'r_ankle',
    'l_hip', 'l_knee', 'l_ankle',
    'r_eye', 'l_eye', 'r_ear', 'l_ear',
)

OPENPOSE_LIMBS = (
    ('neck', 'r_shoulder', (255, 85, 0)),
    ('r_shoulder', 'r_elbow', (255, 170, 0)),
    ('r_elbow', 'r_wrist', (255, 255, 0)),
    ('neck', 'l_shoulder', (170, 255, 0)),
    ('l_shoulder', 'l_elbow', (85, 255, 0)),
    ('l_elbow', 'l_wrist', (0, 255, 0)),
    ('neck', 'r_hip', (0, 255, 85)),
    ('r_hip', 'r_knee', (0, 255, 170)),
    ('r_knee', 'r_ankle', (0, 255, 255)),
    ('neck', 'l_hip', (0, 170, 255)),
    ('l_hip', 'l_knee', (0, 85, 255)),
    ('l_knee', 'l_ankle', (0, 0, 255)),
    ('neck', 'nose', (255, 0, 85)),
    ('nose', 'r_eye', (255, 0, 170)),
    ('r_eye', 'r_ear', (255, 0, 255)),
    ('nose', 'l_eye', (170, 0, 255)),
    ('l_eye', 'l_ear', (85, 0, 255)),
)

OPENPOSE_JOINT_COLORS = {
    'nose': (255, 0, 0),
    'neck': (255, 85, 0),
    'r_shoulder': (255, 170, 0),
    'r_elbow': (255, 255, 0),
    'r_wrist': (170, 255, 0),
    'l_shoulder': (85, 255, 0),
    'l_elbow': (0, 255, 0),
    'l_wrist': (0, 255, 85),
    'r_hip': (0, 255, 170),
    'r_knee': (0, 255, 255),
    'r_ankle': (0, 170, 255),
    'l_hip': (0, 85, 255),
    'l_knee': (0, 0, 255),
    'l_ankle': (85, 0, 255),
    'r_eye': (170, 0, 255),
    'l_eye': (255, 0, 255),
    'r_ear': (255, 0, 170),
    'l_ear': (255, 0, 85),
}

# 归一化局部坐标（身高 = 1.0，脚底 y = 0.0；角色自身正前方 +z，自身右侧 +x，自身左侧 -x）
_BASE_STAND: dict[str, tuple[float, float, float]] = {
    'neck': (0.0, 0.82, 0.0),
    'nose': (0.0, 0.915, 0.062),
    'r_eye': (0.022, 0.935, 0.052),
    'l_eye': (-0.022, 0.935, 0.052),
    'r_ear': (0.052, 0.93, 0.005),
    'l_ear': (-0.052, 0.93, 0.005),
    'r_shoulder': (0.115, 0.805, 0.0),
    'r_elbow': (0.145, 0.635, 0.015),
    'r_wrist': (0.135, 0.485, 0.045),
    'l_shoulder': (-0.115, 0.805, 0.0),
    'l_elbow': (-0.145, 0.635, 0.015),
    'l_wrist': (-0.135, 0.485, 0.045),
    'r_hip': (0.068, 0.515, 0.0),
    'r_knee': (0.072, 0.275, 0.01),
    'r_ankle': (0.074, 0.035, 0.0),
    'l_hip': (-0.068, 0.515, 0.0),
    'l_knee': (-0.072, 0.275, 0.01),
    'l_ankle': (-0.074, 0.035, 0.0),
}

_BASE_SIT: dict[str, tuple[float, float, float]] = {
    'neck': (0.0, 0.635, -0.02),
    'nose': (0.0, 0.73, 0.042),
    'r_eye': (0.022, 0.75, 0.032),
    'l_eye': (-0.022, 0.75, 0.032),
    'r_ear': (0.052, 0.745, -0.015),
    'l_ear': (-0.052, 0.745, -0.015),
    'r_shoulder': (0.115, 0.62, -0.02),
    'r_elbow': (0.14, 0.465, 0.04),
    'r_wrist': (0.095, 0.37, 0.165),
    'l_shoulder': (-0.115, 0.62, -0.02),
    'l_elbow': (-0.14, 0.465, 0.04),
    'l_wrist': (-0.095, 0.37, 0.165),
    'r_hip': (0.072, 0.315, -0.01),
    'r_knee': (0.08, 0.295, 0.235),
    'r_ankle': (0.08, 0.035, 0.245),
    'l_hip': (-0.072, 0.315, -0.01),
    'l_knee': (-0.08, 0.295, 0.235),
    'l_ankle': (-0.08, 0.035, 0.245),
}


def _pose(base: dict[str, tuple[float, float, float]], **overrides: tuple[float, float, float]) -> dict[str, tuple[float, float, float]]:
    out = dict(base)
    out.update(overrides)
    return out


POSE_LABELS: dict[str, str] = {
    'stand': '自然站立',
    'stand_talk': '站立交谈',
    'arms_crossed': '双臂抱胸',
    'point': '抬手指认',
    'phone_look': '站姿看手机',
    'phone_call': '举手机通话',
    'sit': '端坐',
    'sit_desk': '伏案撑桌',
    'sit_phone': '坐姿看手机',
    'sit_turn': '坐姿侧身回头',
    'walk': '行走步态',
    'lean_forward': '前倾逼近',
    'hands_pocket': '双手插兜',
    'hand_raise': '单手举手',
    'slump': '垂头沮丧',
}

POSE_PRESETS: dict[str, dict[str, tuple[float, float, float]]] = {
    'stand': _pose(_BASE_STAND),
    'stand_talk': _pose(
        _BASE_STAND,
        r_elbow=(0.155, 0.655, 0.075),
        r_wrist=(0.075, 0.705, 0.195),
        l_elbow=(-0.14, 0.64, 0.035),
        l_wrist=(-0.11, 0.56, 0.125),
    ),
    'arms_crossed': _pose(
        _BASE_STAND,
        r_elbow=(0.145, 0.665, 0.08),
        r_wrist=(-0.065, 0.685, 0.12),
        l_elbow=(-0.145, 0.66, 0.075),
        l_wrist=(0.065, 0.67, 0.115),
    ),
    'point': _pose(
        _BASE_STAND,
        r_shoulder=(0.115, 0.81, 0.015),
        r_elbow=(0.095, 0.79, 0.175),
        r_wrist=(0.06, 0.795, 0.345),
        l_elbow=(-0.15, 0.64, 0.0),
        l_wrist=(-0.11, 0.525, 0.035),
    ),
    'phone_look': _pose(
        _BASE_STAND,
        nose=(0.0, 0.885, 0.078),
        r_eye=(0.022, 0.908, 0.074),
        l_eye=(-0.022, 0.908, 0.074),
        r_ear=(0.052, 0.922, 0.02),
        l_ear=(-0.052, 0.922, 0.02),
        r_elbow=(0.12, 0.65, 0.085),
        r_wrist=(0.028, 0.705, 0.215),
        l_elbow=(-0.12, 0.65, 0.085),
        l_wrist=(-0.028, 0.705, 0.215),
    ),
    'phone_call': _pose(
        _BASE_STAND,
        r_elbow=(0.175, 0.735, 0.075),
        r_wrist=(0.068, 0.905, 0.035),
        l_elbow=(-0.145, 0.635, 0.015),
        l_wrist=(-0.13, 0.49, 0.04),
    ),
    'sit': _pose(_BASE_SIT),
    'sit_desk': _pose(
        _BASE_SIT,
        neck=(0.0, 0.605, 0.065),
        nose=(0.0, 0.692, 0.135),
        r_eye=(0.022, 0.715, 0.128),
        l_eye=(-0.022, 0.715, 0.128),
        r_ear=(0.052, 0.715, 0.075),
        l_ear=(-0.052, 0.715, 0.075),
        r_shoulder=(0.118, 0.59, 0.06),
        r_elbow=(0.155, 0.455, 0.195),
        r_wrist=(0.045, 0.46, 0.295),
        l_shoulder=(-0.118, 0.59, 0.06),
        l_elbow=(-0.155, 0.455, 0.195),
        l_wrist=(-0.045, 0.46, 0.295),
    ),
    'sit_phone': _pose(
        _BASE_SIT,
        neck=(0.0, 0.62, 0.02),
        nose=(0.0, 0.695, 0.095),
        r_eye=(0.022, 0.72, 0.092),
        l_eye=(-0.022, 0.72, 0.092),
        r_ear=(0.052, 0.728, 0.035),
        l_ear=(-0.052, 0.728, 0.035),
        r_shoulder=(0.115, 0.605, 0.015),
        r_elbow=(0.12, 0.47, 0.11),
        r_wrist=(0.025, 0.52, 0.235),
        l_shoulder=(-0.115, 0.605, 0.015),
        l_elbow=(-0.12, 0.47, 0.11),
        l_wrist=(-0.025, 0.52, 0.235),
    ),
    'sit_turn': _pose(
        _BASE_SIT,
        r_shoulder=(0.085, 0.62, 0.065),
        l_shoulder=(-0.085, 0.62, -0.095),
        nose=(-0.045, 0.73, -0.035),
        r_eye=(-0.025, 0.75, -0.045),
        l_eye=(-0.052, 0.75, -0.008),
        r_ear=(0.028, 0.745, -0.05),
        l_ear=(-0.028, 0.745, 0.03),
        r_elbow=(0.115, 0.47, 0.115),
        r_wrist=(0.035, 0.425, 0.205),
        l_elbow=(-0.12, 0.475, -0.105),
        l_wrist=(-0.075, 0.455, -0.02),
    ),
    'walk': _pose(
        _BASE_STAND,
        r_elbow=(0.14, 0.645, -0.055),
        r_wrist=(0.125, 0.515, -0.125),
        l_elbow=(-0.14, 0.645, 0.065),
        l_wrist=(-0.12, 0.545, 0.165),
        r_knee=(0.072, 0.28, 0.125),
        r_ankle=(0.074, 0.045, 0.195),
        l_knee=(-0.072, 0.275, -0.085),
        l_ankle=(-0.074, 0.065, -0.19),
    ),
    'lean_forward': _pose(
        _BASE_STAND,
        neck=(0.0, 0.785, 0.115),
        nose=(0.0, 0.875, 0.185),
        r_eye=(0.022, 0.896, 0.175),
        l_eye=(-0.022, 0.896, 0.175),
        r_ear=(0.052, 0.896, 0.125),
        l_ear=(-0.052, 0.896, 0.125),
        r_shoulder=(0.118, 0.77, 0.11),
        r_elbow=(0.155, 0.605, 0.135),
        r_wrist=(0.125, 0.47, 0.195),
        l_shoulder=(-0.118, 0.77, 0.11),
        l_elbow=(-0.155, 0.605, 0.135),
        l_wrist=(-0.125, 0.47, 0.195),
        r_ankle=(0.074, 0.035, 0.065),
        l_ankle=(-0.074, 0.035, -0.065),
    ),
    'hands_pocket': _pose(
        _BASE_STAND,
        r_elbow=(0.16, 0.65, -0.01),
        r_wrist=(0.082, 0.51, 0.03),
        l_elbow=(-0.16, 0.65, -0.01),
        l_wrist=(-0.082, 0.51, 0.03),
    ),
    'hand_raise': _pose(
        _BASE_STAND,
        r_shoulder=(0.115, 0.82, 0.0),
        r_elbow=(0.185, 0.955, 0.04),
        r_wrist=(0.16, 1.115, 0.075),
    ),
    'slump': _pose(
        _BASE_STAND,
        neck=(0.0, 0.79, 0.045),
        nose=(0.0, 0.855, 0.112),
        r_eye=(0.022, 0.88, 0.115),
        l_eye=(-0.022, 0.88, 0.115),
        r_ear=(0.052, 0.895, 0.062),
        l_ear=(-0.052, 0.895, 0.062),
        r_shoulder=(0.11, 0.768, 0.055),
        r_elbow=(0.13, 0.605, 0.075),
        r_wrist=(0.11, 0.455, 0.095),
        l_shoulder=(-0.11, 0.768, 0.055),
        l_elbow=(-0.13, 0.605, 0.075),
        l_wrist=(-0.11, 0.455, 0.095),
    ),
}

DEFAULT_CAMERAS = (
    {'id': 'CAM01_wide', 'name': '主视角全景', 'yaw': 0.0, 'pitch': -4.0, 'roll': 0.0, 'fov': 62.0},
    {'id': 'CAM02_right', 'name': '右侧 3/4 视角', 'yaw': 55.0, 'pitch': -3.0, 'roll': 0.0, 'fov': 52.0},
    {'id': 'CAM03_reverse', 'name': '180° 反打视角', 'yaw': 180.0, 'pitch': -4.0, 'roll': 0.0, 'fov': 56.0},
    {'id': 'CAM04_left', 'name': '左侧 3/4 视角', 'yaw': -55.0, 'pitch': -3.0, 'roll': 0.0, 'fov': 52.0},
)

DEFAULT_ACTORS = (
    {
        'id': 'A',
        'name': '主角A',
        'color': '#38bdf8',
        'x': -0.52,
        'y': 0.0,
        'z': 2.6,
        'yaw': 150.0,
        'height': 1.78,
        'pose': 'stand_talk',
        'head_yaw': 8.0,
        'head_pitch': 0.0,
        'visible': True,
    },
    {
        'id': 'B',
        'name': '主角B',
        'color': '#fb7185',
        'x': 0.52,
        'y': 0.0,
        'z': 2.35,
        'yaw': -145.0,
        'height': 1.66,
        'pose': 'arms_crossed',
        'head_yaw': -10.0,
        'head_pitch': 2.0,
        'visible': True,
    },
)


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def validate_camera_job(job: dict[str, Any], jid: str) -> list[str]:
    """校验 camera_project 清单作业字段。"""
    errors: list[str] = []
    if not job.get('panorama'):
        errors.append(f'{jid}：camera_project 缺少 panorama 全景图路径')
    for key in ('yaw', 'pitch', 'roll', 'fov', 'cam_height'):
        if key in job and not _is_finite_number(job[key]):
            errors.append(f'{jid}：{key} 必须是有限数字')
    if _is_finite_number(job.get('pitch')):
        if not (-MAX_PITCH <= float(job['pitch']) <= MAX_PITCH):
            errors.append(f'{jid}：pitch 必须在 -{MAX_PITCH} 至 {MAX_PITCH} 度之间')
    if _is_finite_number(job.get('fov')):
        if not (MIN_FOV <= float(job['fov']) <= MAX_FOV):
            errors.append(f'{jid}：fov 必须在 {MIN_FOV} 至 {MAX_FOV} 度之间')
    if _is_finite_number(job.get('cam_height')):
        if float(job['cam_height']) <= 0:
            errors.append(f'{jid}：cam_height 必须大于 0')
    if job.get('fov_axis', 'vertical') not in FOV_AXES:
        errors.append(f'{jid}：fov_axis 仅支持 vertical 或 horizontal')
    if job.get('primary', 'auto') not in PRIMARY_MODES:
        errors.append(f'{jid}：primary 仅支持 auto / plate / pose / composite')
    if job.get('skeleton_style', 'mannequin') not in SKELETON_STYLES:
        errors.append(f'{jid}：skeleton_style 仅支持 mannequin / openpose / hybrid')
    for dim_key in ('width', 'height'):
        if dim_key in job:
            val = job[dim_key]
            if isinstance(val, bool) or not isinstance(val, int) or not (64 <= val <= 8192):
                errors.append(f'{jid}：{dim_key} 必须是 64–8192 的整数')
    if 'outputs' in job:
        outs = job['outputs']
        if not isinstance(outs, list) or not outs or any(x not in ('plate', 'pose', 'composite') for x in outs):
            errors.append(f'{jid}：outputs 必须是非空数组，元素仅限 plate / pose / composite')
    actors = job.get('actors')
    if actors is not None:
        if not isinstance(actors, list):
            errors.append(f'{jid}：actors 必须是数组')
        else:
            for idx, actor in enumerate(actors):
                if not isinstance(actor, dict):
                    errors.append(f'{jid}：actors[{idx}] 必须是对象')
                    continue
                for num_key in ('x', 'y', 'z', 'yaw', 'height', 'head_yaw', 'head_pitch'):
                    if num_key in actor and not _is_finite_number(actor[num_key]):
                        errors.append(f'{jid}：actors[{idx}].{num_key} 必须是有限数字')
                if _is_finite_number(actor.get('height')) and not (0.3 <= float(actor['height']) <= 3.0):
                    errors.append(f'{jid}：actors[{idx}].height 必须在 0.3–3.0 米之间')
                pose = actor.get('pose', 'stand')
                if pose not in POSE_PRESETS:
                    errors.append(f'{jid}：actors[{idx}] 未知 pose {pose!r}')
                if 'joints' in actor and not isinstance(actor['joints'], dict):
                    errors.append(f'{jid}：actors[{idx}].joints 必须是对象')
    return errors


def camera_basis(yaw_deg: float, pitch_deg: float, roll_deg: float = 0.0) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    """返回相机在世界坐标系下的单位基向量 (forward, right, up)。"""
    yaw = math.radians(float(yaw_deg))
    pitch = math.radians(max(-MAX_PITCH, min(MAX_PITCH, float(pitch_deg))))
    roll = math.radians(float(roll_deg))
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)

    fwd = (sy * cp, sp, cy * cp)
    r0 = (cy, 0.0, -sy)
    u0 = (-sy * sp, cp, -cy * sp)
    right = (r0[0] * cr - u0[0] * sr, r0[1] * cr - u0[1] * sr, r0[2] * cr - u0[2] * sr)
    up = (r0[0] * sr + u0[0] * cr, r0[1] * sr + u0[1] * cr, r0[2] * sr + u0[2] * cr)
    return fwd, right, up


def half_extents(width: int, height: int, fov_deg: float, fov_axis: str = 'vertical') -> tuple[float, float]:
    """计算单位焦距成像平面的 (half_w, half_h)。"""
    aspect = width / float(height)
    t = math.tan(math.radians(max(MIN_FOV, min(MAX_FOV, float(fov_deg)))) * 0.5)
    if fov_axis == 'horizontal':
        return t, t / aspect
    return t * aspect, t


def ray_to_equirect(dx: float, dy: float, dz: float) -> tuple[float, float, float]:
    """将世界方向向量映射为等距柱状投影 UV (u in [0,1), v in [0,1]) 与纬度 lat (弧度)。"""
    inv_len = 1.0 / math.sqrt(dx * dx + dy * dy + dz * dz)
    dx *= inv_len
    dy = max(-1.0, min(1.0, dy * inv_len))
    dz *= inv_len
    lon = math.atan2(dx, dz)
    lat = math.asin(dy)
    u = (lon / (2.0 * math.pi) + 0.5) % 1.0
    v = 0.5 - lat / math.pi
    return u, v, lat


def project_point(
    pt: tuple[float, float, float],
    cam_pos: tuple[float, float, float],
    basis: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
    half_w: float,
    half_h: float,
    width: int,
    height: int,
) -> tuple[float, float, float]:
    """将世界 3D 点投影到屏幕像素坐标，返回 (px, py, depth_cz)。"""
    fwd, right, up = basis
    rx = pt[0] - cam_pos[0]
    ry = pt[1] - cam_pos[1]
    rz = pt[2] - cam_pos[2]
    cz = rx * fwd[0] + ry * fwd[1] + rz * fwd[2]
    cx = rx * right[0] + ry * right[1] + rz * right[2]
    cy = rx * up[0] + ry * up[1] + rz * up[2]
    if cz <= 1e-6:
        return (0.0, 0.0, cz)
    px = (cx / (cz * half_w) + 1.0) * 0.5 * width
    py = (1.0 - cy / (cz * half_h)) * 0.5 * height
    return (px, py, cz)


def _to_cam(
    pt: tuple[float, float, float],
    cam_pos: tuple[float, float, float],
    basis: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
) -> tuple[float, float, float]:
    fwd, right, up = basis
    rx = pt[0] - cam_pos[0]
    ry = pt[1] - cam_pos[1]
    rz = pt[2] - cam_pos[2]
    return (
        rx * right[0] + ry * right[1] + rz * right[2],
        rx * up[0] + ry * up[1] + rz * up[2],
        rx * fwd[0] + ry * fwd[1] + rz * fwd[2],
    )


def project_segment(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    cam_pos: tuple[float, float, float],
    basis: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
    half_w: float,
    half_h: float,
    width: int,
    height: int,
) -> tuple[tuple[float, float], tuple[float, float], float] | None:
    """带近平面裁剪 (cz >= NEAR_Z) 的 3D 线段投影，防止相机后方骨骼拉丝爆炸。"""
    a = _to_cam(p0, cam_pos, basis)
    b = _to_cam(p1, cam_pos, basis)
    if a[2] < NEAR_Z and b[2] < NEAR_Z:
        return None
    if a[2] < NEAR_Z:
        t = (NEAR_Z - a[2]) / (b[2] - a[2])
        a = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, NEAR_Z)
    elif b[2] < NEAR_Z:
        t = (NEAR_Z - b[2]) / (a[2] - b[2])
        b = (b[0] + (a[0] - b[0]) * t, b[1] + (a[1] - b[1]) * t, NEAR_Z)
    ax = (a[0] / (a[2] * half_w) + 1.0) * 0.5 * width
    ay = (1.0 - a[1] / (a[2] * half_h)) * 0.5 * height
    bx = (b[0] / (b[2] * half_w) + 1.0) * 0.5 * width
    by = (1.0 - b[1] / (b[2] * half_h)) * 0.5 * height
    return (ax, ay), (bx, by), 0.5 * (a[2] + b[2])


def resolve_dimensions(job: dict[str, Any]) -> tuple[int, int]:
    """根据 width/height 或 aspect + size 计算输出分辨率（32 像素对齐）。"""
    if job.get('width') and job.get('height'):
        return int(job['width']), int(job['height'])
    aspect = str(job.get('aspect') or '9:16')
    size = str(job.get('size') or '1K')
    return G.image_dims(aspect, size, [])


def _sample_bilinear_rgb(px_access: Any, sw: int, sh: int, sx: float, sy: float) -> tuple[int, int, int]:
    sx = sx % sw
    sy = max(0.0, min(sh - 1.0, sy))
    x0 = int(math.floor(sx))
    y0 = int(math.floor(sy))
    x1 = (x0 + 1) % sw
    y1 = min(y0 + 1, sh - 1)
    fx = sx - x0
    fy = sy - y0
    c00 = px_access[x0, y0]
    c10 = px_access[x1, y0]
    c01 = px_access[x0, y1]
    c11 = px_access[x1, y1]
    w00 = (1.0 - fx) * (1.0 - fy)
    w10 = fx * (1.0 - fy)
    w01 = (1.0 - fx) * fy
    w11 = fx * fy
    return (
        int(c00[0] * w00 + c10[0] * w10 + c01[0] * w01 + c11[0] * w11 + 0.5),
        int(c00[1] * w00 + c10[1] * w10 + c01[1] * w01 + c11[1] * w11 + 0.5),
        int(c00[2] * w00 + c10[2] * w10 + c01[2] * w01 + c11[2] * w11 + 0.5),
    )


def project_equirectangular(
    pano: Any,
    width: int,
    height: int,
    yaw: float = 0.0,
    pitch: float = 0.0,
    roll: float = 0.0,
    fov: float = DEFAULT_FOV,
    fov_axis: str = 'vertical',
) -> Any:
    """将等距柱状 360° 全景图纯旋转透视切片为 PIL.Image (RGB)。

    优先使用 numpy（若环境已装）做逐像素双线性采样；否则使用 Pillow C 级 Image.Transform.MESH
    分块双线性重映射，并对 ±180° 接缝自动做水平平铺无缝衔接、对 ±90° 极点块做逐像素精确采样。
    """
    from PIL import Image

    src = pano.convert('RGB')
    sw, sh = src.size
    fwd, right, up = camera_basis(yaw, pitch, roll)
    half_w, half_h = half_extents(width, height, fov, fov_axis)

    try:
        import numpy as np  # type: ignore

        arr = np.asarray(src, dtype=np.float32)
        xs = ((np.arange(width, dtype=np.float32) + 0.5) / width * 2.0 - 1.0) * half_w
        ys = (1.0 - (np.arange(height, dtype=np.float32) + 0.5) / height * 2.0) * half_h
        nx, ny = np.meshgrid(xs, ys)
        dx = fwd[0] + nx * right[0] + ny * up[0]
        dy = fwd[1] + nx * right[1] + ny * up[1]
        dz = fwd[2] + nx * right[2] + ny * up[2]
        inv = 1.0 / np.sqrt(dx * dx + dy * dy + dz * dz)
        lon = np.arctan2(dx * inv, dz * inv)
        lat = np.arcsin(np.clip(dy * inv, -1.0, 1.0))
        sx = np.mod((lon / (2.0 * math.pi) + 0.5) * sw - 0.5, sw)
        sy = np.clip((0.5 - lat / math.pi) * sh - 0.5, 0.0, sh - 1.0)
        x0 = np.floor(sx).astype(np.int32)
        y0 = np.floor(sy).astype(np.int32)
        x1 = (x0 + 1) % sw
        y1 = np.minimum(y0 + 1, sh - 1)
        fx = (sx - x0)[..., None]
        fy = (sy - y0)[..., None]
        out = (
            arr[y0, x0] * ((1.0 - fx) * (1.0 - fy))
            + arr[y0, x1] * (fx * (1.0 - fy))
            + arr[y1, x0] * ((1.0 - fx) * fy)
            + arr[y1, x1] * (fx * fy)
        )
        return Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8), mode='RGB')
    except ImportError:
        pass

    step = 8 if float(fov) > 95.0 else 16
    xs = list(range(0, width, step))
    if xs[-1] != width:
        xs.append(width)
    ys = list(range(0, height, step))
    if ys[-1] != height:
        ys.append(height)

    cols = len(xs)
    rows = len(ys)
    fx_v, fy_v, fz_v = fwd
    rx_v, ry_v, rz_v = right
    ux_v, uy_v, uz_v = up
    inv_w = 2.0 / width
    inv_h = 2.0 / height
    inv_2pi = 1.0 / (2.0 * math.pi)
    inv_pi = 1.0 / math.pi
    nx_list = [(x * inv_w - 1.0) * half_w for x in xs]
    ny_list = [(1.0 - y * inv_h) * half_h for y in ys]

    grid_u = [0.0] * (rows * cols)
    grid_v = [0.0] * (rows * cols)
    grid_lat = [0.0] * (rows * cols)
    pole_rad = math.radians(80.0)

    for r, ny in enumerate(ny_list):
        base_x = fx_v + ny * ux_v
        base_y = fy_v + ny * uy_v
        base_z = fz_v + ny * uz_v
        row_off = r * cols
        for c, nx in enumerate(nx_list):
            dx = base_x + nx * rx_v
            dy = base_y + nx * ry_v
            dz = base_z + nx * rz_v
            inv_len = 1.0 / math.sqrt(dx * dx + dy * dy + dz * dz)
            dy_n = dy * inv_len
            if dy_n > 1.0:
                dy_n = 1.0
            elif dy_n < -1.0:
                dy_n = -1.0
            lat = math.asin(dy_n)
            u = (math.atan2(dx * inv_len, dz * inv_len) * inv_2pi + 0.5) % 1.0
            v = 0.5 - lat * inv_pi
            idx = row_off + c
            grid_u[idx] = u * sw
            grid_v[idx] = max(0.0, min(sh - 1e-4, v * sh))
            grid_lat[idx] = abs(lat)

    half_sw = sw * 0.5
    mesh_main: list[tuple[tuple[int, int, int, int], tuple[float, ...]]] = []
    mesh_seam: list[tuple[tuple[int, int, int, int], tuple[float, ...]]] = []
    exact_tiles: list[tuple[int, int, int, int]] = []

    for r in range(rows - 1):
        y0, y1 = ys[r], ys[r + 1]
        r0 = r * cols
        r1 = r0 + cols
        for c in range(cols - 1):
            x0, x1 = xs[c], xs[c + 1]
            i_nw, i_ne = r0 + c, r0 + c + 1
            i_sw, i_se = r1 + c, r1 + c + 1
            if max(grid_lat[i_nw], grid_lat[i_ne], grid_lat[i_sw], grid_lat[i_se]) >= pole_rad:
                exact_tiles.append((x0, y0, x1, y1))
                continue
            u_nw, u_sw, u_se, u_ne = grid_u[i_nw], grid_u[i_sw], grid_u[i_se], grid_u[i_ne]
            v_nw, v_sw, v_se, v_ne = grid_v[i_nw], grid_v[i_sw], grid_v[i_se], grid_v[i_ne]
            bbox = (x0, y0, x1, y1)
            if max(u_nw, u_sw, u_se, u_ne) - min(u_nw, u_sw, u_se, u_ne) > half_sw:
                u_nw = u_nw + sw if u_nw < half_sw else u_nw
                u_sw = u_sw + sw if u_sw < half_sw else u_sw
                u_se = u_se + sw if u_se < half_sw else u_se
                u_ne = u_ne + sw if u_ne < half_sw else u_ne
                mesh_seam.append((bbox, (u_nw, v_nw, u_sw, v_sw, u_se, v_se, u_ne, v_ne)))
            else:
                mesh_main.append((bbox, (u_nw, v_nw, u_sw, v_sw, u_se, v_se, u_ne, v_ne)))

    if mesh_seam:
        wrapped = Image.new('RGB', (sw * 2, sh))
        wrapped.paste(src, (0, 0))
        wrapped.paste(src, (sw, 0))
        out = wrapped.transform((width, height), Image.Transform.MESH, mesh_main + mesh_seam, resample=Image.Resampling.BILINEAR)
    else:
        out = src.transform((width, height), Image.Transform.MESH, mesh_main, resample=Image.Resampling.BILINEAR)

    if exact_tiles:
        src_px = src.load()
        out_px = out.load()
        for x0, y0, x1, y1 in exact_tiles:
            for py in range(y0, y1):
                ny = (1.0 - (py + 0.5) / height * 2.0) * half_h
                bx = fx_v + ny * ux_v
                by = fy_v + ny * uy_v
                bz = fz_v + ny * uz_v
                for px in range(x0, x1):
                    nx = ((px + 0.5) / width * 2.0 - 1.0) * half_w
                    u, v, _ = ray_to_equirect(bx + nx * rx_v, by + nx * ry_v, bz + nx * rz_v)
                    out_px[px, py] = _sample_bilinear_rgb(src_px, sw, sh, u * sw - 0.5, v * sh - 0.5)
    return out


def _parse_hex_color(value: str | None, fallback: str = '#38bdf8') -> tuple[int, int, int]:
    raw = str(value or fallback).strip().lstrip('#')
    if len(raw) == 3:
        raw = ''.join(ch * 2 for ch in raw)
    if len(raw) != 6:
        raw = fallback.lstrip('#')
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return (56, 189, 248)


def actor_world_joints(actor: dict[str, Any]) -> dict[str, tuple[float, float, float]]:
    """计算单个角色在世界坐标系中的 18 个 3D 关节点（含头部独立偏航/俯仰与可选关节覆写）。"""
    pose_name = str(actor.get('pose') or 'stand')
    local = dict(POSE_PRESETS.get(pose_name, POSE_PRESETS['stand']))
    for name, coords in (actor.get('joints') or {}).items():
        if name in local and isinstance(coords, (list, tuple)) and len(coords) == 3:
            local[name] = (float(coords[0]), float(coords[1]), float(coords[2]))

    head_yaw = math.radians(float(actor.get('head_yaw', 0.0)))
    head_pitch = math.radians(float(actor.get('head_pitch', 0.0)))
    if head_yaw or head_pitch:
        nx, ny, nz = local['neck']
        chy, shy = math.cos(head_yaw), math.sin(head_yaw)
        chp, shp = math.cos(head_pitch), math.sin(head_pitch)
        for hk in ('nose', 'r_eye', 'l_eye', 'r_ear', 'l_ear'):
            jx, jy, jz = local[hk][0] - nx, local[hk][1] - ny, local[hk][2] - nz
            # 先 pitch (+抬头)，再 yaw (+向右看，朝自身 +x 转)
            py = jy * chp + jz * shp
            pz = -jy * shp + jz * chp
            rx = jx * chy + pz * shy
            rz = -jx * shy + pz * chy
            local[hk] = (nx + rx, ny + py, nz + rz)

    ax = float(actor.get('x', 0.0))
    ay = float(actor.get('y', 0.0))
    az = float(actor.get('z', 2.5))
    h = float(actor.get('height', 1.72))
    yaw = math.radians(float(actor.get('yaw', 180.0)))
    cy, sy = math.cos(yaw), math.sin(yaw)

    world: dict[str, tuple[float, float, float]] = {}
    for name, (lx, ly, lz) in local.items():
        sx, sy_m, sz = lx * h, ly * h, lz * h
        # yaw=0 朝 +Z；+yaw 向右转朝 +X
        wx = ax + sx * cy + sz * sy
        wy = ay + sy_m
        wz = az - sx * sy + sz * cy
        world[name] = (wx, wy, wz)
    return world


def _actor_head_center(world: dict[str, tuple[float, float, float]]) -> tuple[float, float, float]:
    le, re_ = world['l_ear'], world['r_ear']
    return ((le[0] + re_[0]) * 0.5, (le[1] + re_[1]) * 0.5, (le[2] + re_[2]) * 0.5)


def _draw_capsule(draw: Any, a: tuple[float, float], b: tuple[float, float], radius: float, fill: tuple[int, int, int, int]) -> None:
    r = max(1.0, radius)
    draw.line([a, b], fill=fill, width=max(2, int(round(r * 2.0))))
    draw.ellipse((a[0] - r, a[1] - r, a[0] + r, a[1] + r), fill=fill)
    draw.ellipse((b[0] - r, b[1] - r, b[0] + r, b[1] + r), fill=fill)


def _draw_guides(overlay: Any, width: int, height: int, basis: Any, half_w: float, half_h: float) -> None:
    from PIL import ImageDraw

    draw = ImageDraw.Draw(overlay, 'RGBA')
    grid_col = (255, 255, 255, 68)
    for k in (1, 2):
        gx = int(round(width * k / 3.0))
        gy = int(round(height * k / 3.0))
        draw.line([(gx, 0), (gx, height)], fill=grid_col, width=1)
        draw.line([(0, gy), (width, gy)], fill=grid_col, width=1)
    # 地平线（沿 y=0 采样 32 段）
    pts = []
    cam_pos = (0.0, 0.0, 0.0)
    fwd = basis[0]
    base_yaw = math.atan2(fwd[0], fwd[2])
    for i in range(65):
        ang = base_yaw + (i / 64.0 - 0.5) * math.pi * 1.1
        p = (math.sin(ang) * 10.0, 0.0, math.cos(ang) * 10.0)
        sx, sy, cz = project_point(p, cam_pos, basis, half_w, half_h, width, height)
        if cz > NEAR_Z:
            pts.append((sx, sy))
        else:
            if len(pts) >= 2:
                draw.line(pts, fill=(56, 189, 248, 120), width=2)
            pts = []
    if len(pts) >= 2:
        draw.line(pts, fill=(56, 189, 248, 120), width=2)


def render_actors_layer(
    width: int,
    height: int,
    actors: list[dict[str, Any]],
    basis: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]],
    half_w: float,
    half_h: float,
    cam_height: float = DEFAULT_CAM_HEIGHT,
    style: str = 'mannequin',
    show_labels: bool = True,
    opaque_bg: tuple[int, int, int] | None = None,
) -> Any:
    """按画家算法由远及近绘制多人 3D 人偶/OpenPose 骨骼层。"""
    from PIL import Image, ImageDraw

    if opaque_bg is not None:
        canvas = Image.new('RGBA', (width, height), (*opaque_bg, 255))
    else:
        canvas = Image.new('RGBA', (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas, 'RGBA')
    cam_pos = (0.0, float(cam_height), 0.0)
    focal_px = height / (2.0 * half_h)

    prepared: list[tuple[float, int, dict[str, Any], dict[str, tuple[float, float, float]]]] = []
    for idx, actor in enumerate(actors or []):
        if actor.get('visible') is False:
            continue
        joints = actor_world_joints(actor)
        neck = joints['neck']
        depth = _to_cam(neck, cam_pos, basis)[2]
        prepared.append((depth, idx, actor, joints))
    # 由远及近排序
    prepared.sort(key=lambda item: item[0], reverse=True)

    for _, idx, actor, joints in prepared:
        rgb = _parse_hex_color(actor.get('color'), ACTOR_PALETTE[idx % len(ACTOR_PALETTE)])
        h_m = float(actor.get('height', 1.72))

        if style in ('mannequin', 'hybrid'):
            # 地面接触阴影椭圆（3D 圆投影）
            ax, ay, az = float(actor.get('x', 0.0)), float(actor.get('y', 0.0)), float(actor.get('z', 2.5))
            foot_ring = []
            for k in range(16):
                ang = k * (2.0 * math.pi / 16.0)
                pt = (ax + math.cos(ang) * 0.24 * h_m / 1.72, ay, az + math.sin(ang) * 0.18 * h_m / 1.72)
                sx, sy, cz = project_point(pt, cam_pos, basis, half_w, half_h, width, height)
                if cz > NEAR_Z:
                    foot_ring.append((sx, sy))
            if len(foot_ring) >= 6:
                draw.polygon(foot_ring, fill=(0, 0, 0, 72))

            body_alpha = 158 if style == 'mannequin' else 108
            limb_fill = (*rgb, body_alpha)
            dark_fill = (max(0, int(rgb[0] * 0.7)), max(0, int(rgb[1] * 0.7)), max(0, int(rgb[2] * 0.7)), body_alpha + 25)

            # 躯干梯形
            torso_keys = ('l_shoulder', 'r_shoulder', 'r_hip', 'l_hip')
            torso_pts = []
            for tk in torso_keys:
                sx, sy, cz = project_point(joints[tk], cam_pos, basis, half_w, half_h, width, height)
                if cz > NEAR_Z:
                    torso_pts.append((sx, sy))
            if len(torso_pts) == 4:
                draw.polygon(torso_pts, fill=(*rgb, body_alpha), outline=(255, 255, 255, 190))

            # 四肢胶囊
            limb_defs = (
                ('r_hip', 'r_knee', 0.044),
                ('r_knee', 'r_ankle', 0.032),
                ('l_hip', 'l_knee', 0.044),
                ('l_knee', 'l_ankle', 0.032),
                ('r_shoulder', 'r_elbow', 0.033),
                ('r_elbow', 'r_wrist', 0.025),
                ('l_shoulder', 'l_elbow', 0.033),
                ('l_elbow', 'l_wrist', 0.025),
            )
            for k0, k1, rad_ratio in limb_defs:
                seg = project_segment(joints[k0], joints[k1], cam_pos, basis, half_w, half_h, width, height)
                if seg:
                    pa, pb, mid_z = seg
                    rad_px = max(2.0, (rad_ratio * h_m) * focal_px / max(mid_z, NEAR_Z))
                    _draw_capsule(draw, pa, pb, rad_px, limb_fill if 'l_' in k0 else dark_fill)

            # 颈部与头部球体 + 视线朝向指示线
            hc = _actor_head_center(joints)
            neck_seg = project_segment(joints['neck'], hc, cam_pos, basis, half_w, half_h, width, height)
            if neck_seg:
                _draw_capsule(draw, neck_seg[0], neck_seg[1], max(2.0, (0.024 * h_m) * focal_px / max(neck_seg[2], NEAR_Z)), dark_fill)
            hsx, hsy, hcz = project_point(hc, cam_pos, basis, half_w, half_h, width, height)
            if hcz > NEAR_Z:
                hr_x = max(4.0, (0.062 * h_m) * focal_px / hcz)
                hr_y = hr_x * 1.18
                draw.ellipse(
                    (hsx - hr_x, hsy - hr_y, hsx + hr_x, hsy + hr_y),
                    fill=(*rgb, min(230, body_alpha + 40)),
                    outline=(255, 255, 255, 220),
                    width=max(1, int(round(hr_x * 0.1))),
                )
                nose = joints['nose']
                eye_end = (hc[0] + (nose[0] - hc[0]) * 3.0, hc[1] + (nose[1] - hc[1]) * 2.2, hc[2] + (nose[2] - hc[2]) * 3.0)
                gaze = project_segment(hc, eye_end, cam_pos, basis, half_w, half_h, width, height)
                if gaze:
                    draw.line([gaze[0], gaze[1]], fill=(255, 255, 255, 235), width=max(2, int(round(hr_x * 0.16))))

        if style in ('openpose', 'hybrid'):
            alpha = 255 if style == 'openpose' else 230
            for k0, k1, col in OPENPOSE_LIMBS:
                seg = project_segment(joints[k0], joints[k1], cam_pos, basis, half_w, half_h, width, height)
                if seg:
                    pa, pb, mid_z = seg
                    lw = max(2.0, (0.014 * h_m) * focal_px / max(mid_z, NEAR_Z))
                    if k0 in ('nose', 'r_eye', 'l_eye'):
                        lw = max(1.5, lw * 0.65)
                    _draw_capsule(draw, pa, pb, lw, (*col, alpha))
            for jk in JOINT_NAMES:
                sx, sy, cz = project_point(joints[jk], cam_pos, basis, half_w, half_h, width, height)
                if cz > NEAR_Z:
                    jr = max(2.0, (0.016 * h_m) * focal_px / cz)
                    if jk in ('r_eye', 'l_eye', 'r_ear', 'l_ear'):
                        jr = max(1.5, jr * 0.72)
                    col = OPENPOSE_JOINT_COLORS[jk]
                    draw.ellipse((sx - jr, sy - jr, sx + jr, sy + jr), fill=(*col, alpha))

        if show_labels and style != 'openpose':
            top_pt = (
                joints['neck'][0],
                max(joints['l_eye'][1], joints['r_eye'][1], joints['neck'][1] + 0.12 * h_m) + 0.09 * h_m,
                joints['neck'][2],
            )
            lx, ly, lcz = project_point(top_pt, cam_pos, basis, half_w, half_h, width, height)
            if lcz > NEAR_Z and -80 <= lx <= width + 80 and -40 <= ly <= height + 40:
                aid = str(actor.get('id') or f'P{idx + 1}')
                tag = aid if not actor.get('name') or actor.get('name') == aid else f"{aid}:{actor['name']}"
                # Pillow 默认字体不支持中文时退回 ASCII ID，避免乱码方块
                try:
                    safe_tag = tag.encode('latin-1')
                    label_text = safe_tag.decode('latin-1')
                except UnicodeEncodeError:
                    label_text = aid
                tw = max(24, len(label_text) * 7 + 12)
                th = 18
                bx0 = max(2, min(width - tw - 2, lx - tw * 0.5))
                by0 = max(2, min(height - th - 2, ly - th))
                draw.rounded_rectangle((bx0, by0, bx0 + tw, by0 + th), radius=4, fill=(12, 18, 28, 210), outline=(*rgb, 245), width=2)
                draw.text((bx0 + 6, by0 + 3), label_text, fill=(245, 248, 255, 255))

    return canvas


def render_camera_project(
    panorama_path: Path,
    job: dict[str, Any],
    output_dir: Path,
) -> tuple[list[tuple[str, Path]], int, dict[str, Any]]:
    """执行单个 camera_project 作业并写出 PNG，返回 ([(role, path), ...], primary_index, info)。"""
    from PIL import Image

    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    jid = str(job['id'])
    width, height = resolve_dimensions(job)
    yaw = float(job.get('yaw', 0.0))
    pitch = float(job.get('pitch', 0.0))
    roll = float(job.get('roll', 0.0))
    fov = float(job.get('fov', DEFAULT_FOV))
    fov_axis = str(job.get('fov_axis') or 'vertical')
    cam_height = float(job.get('cam_height', DEFAULT_CAM_HEIGHT))
    style = str(job.get('skeleton_style') or 'mannequin')
    show_labels = bool(job.get('show_labels', True))
    show_grid = bool(job.get('show_grid', False))
    actors = [a for a in (job.get('actors') or []) if a.get('visible') is not False]

    requested_primary = str(job.get('primary') or 'auto')
    if requested_primary == 'auto':
        primary_role = 'composite' if actors else 'plate'
    else:
        primary_role = requested_primary

    if job.get('outputs'):
        roles = list(dict.fromkeys(str(x) for x in job['outputs']))
        if primary_role not in roles:
            roles.append(primary_role)
    elif actors:
        roles = ['plate', 'pose', 'composite']
    else:
        roles = ['plate']
        if primary_role not in roles:
            roles.append(primary_role)

    with Image.open(panorama_path) as pano:
        plate_img = project_equirectangular(pano, width, height, yaw, pitch, roll, fov, fov_axis)

    basis = camera_basis(yaw, pitch, roll)
    half_w, half_h = half_extents(width, height, fov, fov_axis)

    saved: list[tuple[str, Path]] = []
    for role in roles:
        target = output_dir / f'{jid}_{role}.png'
        if role == 'plate':
            img = plate_img.copy()
            if show_grid:
                ov = Image.new('RGBA', (width, height), (0, 0, 0, 0))
                _draw_guides(ov, width, height, basis, half_w, half_h)
                img = Image.alpha_composite(img.convert('RGBA'), ov).convert('RGB')
            img.save(target, format='PNG')
        elif role == 'pose':
            pose_img = render_actors_layer(
                width, height, actors, basis, half_w, half_h,
                cam_height=cam_height, style='openpose', show_labels=False, opaque_bg=(0, 0, 0),
            ).convert('RGB')
            pose_img.save(target, format='PNG')
        elif role == 'composite':
            base_rgba = plate_img.convert('RGBA')
            if show_grid:
                ov = Image.new('RGBA', (width, height), (0, 0, 0, 0))
                _draw_guides(ov, width, height, basis, half_w, half_h)
                base_rgba = Image.alpha_composite(base_rgba, ov)
            layer = render_actors_layer(
                width, height, actors, basis, half_w, half_h,
                cam_height=cam_height, style=style, show_labels=show_labels, opaque_bg=None,
            )
            Image.alpha_composite(base_rgba, layer).convert('RGB').save(target, format='PNG')
        saved.append((role, target))

    primary_index = next((i for i, (role, _) in enumerate(saved) if role == primary_role), 0)
    info = {
        'width': width,
        'height': height,
        'yaw': yaw,
        'pitch': pitch,
        'roll': roll,
        'fov': fov,
        'fov_axis': fov_axis,
        'cam_height': cam_height,
        'actor_count': len(actors),
        'primary_role': saved[primary_index][0],
        'roles': [role for role, _ in saved],
    }
    return saved, primary_index, info


def make_calibration_panorama(width: int = 1024, height: int = 512) -> Any:
    """生成 2:1 合成 360° 校准房间全景图（便于无全景图时快速测试与离线预览）。"""
    from PIL import Image, ImageDraw

    img = Image.new('RGB', (width, height), (28, 36, 48))
    draw = ImageDraw.Draw(img)
    horizon = height // 2
    # 天花板与地面渐变感
    draw.rectangle((0, 0, width, horizon), fill=(32, 44, 62))
    draw.rectangle((0, horizon, width, height), fill=(40, 38, 36))
    # 经纬网格（每 15° 一条线，每 45° 加亮）
    for deg in range(-180, 181, 15):
        x = int(round((deg + 180.0) / 360.0 * width)) % width
        major = (deg % 45 == 0)
        draw.line([(x, 0), (x, height)], fill=(96, 130, 170) if major else (52, 68, 88), width=2 if major else 1)
    for deg in range(-75, 76, 15):
        y = int(round((0.5 - deg / 180.0) * height))
        major = (deg == 0 or deg % 45 == 0)
        col = (56, 189, 248) if deg == 0 else ((96, 130, 170) if major else (52, 68, 88))
        draw.line([(0, y), (width, y)], fill=col, width=2 if major else 1)
    # 4 个主方向色块地标（前/右/后/左）
    markers = (
        (0, 'FRONT +Z (0)', (56, 189, 248)),
        (90, 'RIGHT +X (+90)', (74, 222, 128)),
        (-90, 'LEFT -X (-90)', (250, 204, 21)),
        (180, 'BACK -Z (180)', (251, 113, 133)),
    )
    for deg, label, col in markers:
        cx = int(round(((deg + 180.0) % 360.0) / 360.0 * width))
        for offset in (0, -width, width):
            x = cx + offset
            if -120 <= x <= width + 120:
                draw.rectangle((x - 54, horizon - 38, x + 54, horizon + 38), outline=col, width=3)
                draw.text((x - 42, horizon - 6), label, fill=col)
    return img


def _encode_preview_data_uri(pano_path: Path, max_width: int = 2048) -> str:
    from PIL import Image

    with Image.open(pano_path) as im:
        rgb = im.convert('RGB')
        if rgb.width > max_width:
            ratio = max_width / float(rgb.width)
            rgb = rgb.resize((max_width, max(1, int(round(rgb.height * ratio)))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format='JPEG', quality=86, optimize=True)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def normalize_scene(data: dict[str, Any]) -> dict[str, Any]:
    """规范化 scene.json 结构。"""
    aspect = str(data.get('aspect') or '9:16')
    size = str(data.get('size') or '2K')
    cam_height = float(data.get('cam_height', DEFAULT_CAM_HEIGHT))
    skeleton_style = str(data.get('skeleton_style') or 'mannequin')
    if skeleton_style not in SKELETON_STYLES:
        skeleton_style = 'mannequin'
    actors = [dict(a) for a in (data.get('actors') if data.get('actors') is not None else DEFAULT_ACTORS)]
    cameras = [dict(c) for c in (data.get('cameras') if data.get('cameras') is not None else DEFAULT_CAMERAS)]
    return {
        'schema_version': 1,
        'title': str(data.get('title') or '未命名 360° 场景'),
        'panorama': str(data.get('panorama') or ''),
        'aspect': aspect,
        'size': size,
        'cam_height': cam_height,
        'fov_axis': str(data.get('fov_axis') or 'vertical'),
        'skeleton_style': skeleton_style,
        'show_labels': bool(data.get('show_labels', True)),
        'image_profile': str(data.get('image_profile') or 'none'),
        'actors': actors,
        'cameras': cameras,
    }


def compile_scene_manifest(scene: dict[str, Any], panorama_rel: str, image_profile: str | None = None) -> dict[str, Any]:
    """将 scene.json 编译为可直接执行的 h3studio manifest.json。"""
    norm = normalize_scene(scene)
    pano_ref = panorama_rel or norm['panorama']
    if not pano_ref:
        raise ValueError('编译 manifest 需要指定 panorama 全景图路径')
    eff_img_profile = image_profile if image_profile is not None else norm.get('image_profile', 'none')
    if eff_img_profile == 'auto':
        eff_img_profile = 'h3-image-int8'

    jobs: list[dict[str, Any]] = []
    for idx, cam in enumerate(norm['cameras']):
        cid = str(cam.get('id') or f'CAM{idx + 1:02d}')
        cam_actors = cam['actors'] if 'actors' in cam and cam['actors'] is not None else norm['actors']
        active_actors = [a for a in cam_actors if a.get('visible') is not False]
        job: dict[str, Any] = {
            'id': cid,
            'type': 'camera_project',
            'panorama': pano_ref,
            'yaw': float(cam.get('yaw', 0.0)),
            'pitch': float(cam.get('pitch', 0.0)),
            'roll': float(cam.get('roll', 0.0)),
            'fov': float(cam.get('fov', DEFAULT_FOV)),
            'fov_axis': str(cam.get('fov_axis') or norm['fov_axis']),
            'cam_height': float(cam.get('cam_height', norm['cam_height'])),
            'aspect': str(cam.get('aspect') or norm['aspect']),
            'size': str(cam.get('size') or norm['size']),
            'skeleton_style': str(cam.get('skeleton_style') or norm['skeleton_style']),
            'primary': str(cam.get('primary') or ('composite' if active_actors else 'plate')),
            'show_labels': bool(cam.get('show_labels', norm['show_labels'])),
            'show_grid': bool(cam.get('show_grid', False)),
            'actors': [dict(a) for a in active_actors],
        }
        if cam.get('name'):
            job['metadata'] = {'name': str(cam['name'])}
        jobs.append(job)

        prompt = str(cam.get('prompt') or '').strip()
        if prompt and eff_img_profile and eff_img_profile != 'none':
            refs = [f'@{cid}'] + [str(r) for r in (cam.get('character_refs') or []) if str(r).strip()]
            img_job: dict[str, Any] = {
                'id': f'{cid}_frame',
                'type': 'image',
                'profile': eff_img_profile,
                'aspect': job['aspect'],
                'size': job['size'],
                'inputs': refs,
                'prompt': prompt,
            }
            if eff_img_profile.startswith('h3-image'):
                img_job['steps'] = int(cam.get('steps') or 6)
            jobs.append(img_job)

    return {
        'schema_version': 3,
        'title': norm['title'],
        'jobs': jobs,
    }


def build_stage_html(scene: dict[str, Any], pano_data_uri: str = '') -> str:
    """生成单文件零依赖离线 WebGL 360° 机位与多人骨骼占位 HTML。"""
    payload = {
        'scene': normalize_scene(scene),
        'panoDataUri': pano_data_uri,
        'poses': {k: {jn: list(pt) for jn, pt in v.items()} for k, v in POSE_PRESETS.items()},
        'poseLabels': POSE_LABELS,
        'limbs': [[a, b, list(c)] for a, b, c in OPENPOSE_LIMBS],
        'jointColors': {k: list(v) for k, v in OPENPOSE_JOINT_COLORS.items()},
        'palette': list(ACTOR_PALETTE),
        'aspects': {k: list(v) for k, v in G.ASPECTS.items()},
        'sizes': dict(G.IMAGE_SIZES),
    }
    raw = json.dumps(payload, ensure_ascii=False).replace('</', '<\\/')
    return TEMPLATE.read_text(encoding='utf-8').replace('__STAGE_PAYLOAD__', raw)


def write_scene_stage(
    source: Path | None,
    output_dir: Path,
    *,
    aspect: str | None = None,
    size: str | None = None,
    embed_pano: bool = True,
    max_preview_width: int = 2048,
    image_profile: str | None = None,
    title: str | None = None,
) -> dict[str, Path]:
    """根据全景图或 scene.json 生成 stage.html、scene.json 与 manifest.json。"""
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    pano_path: Path | None = None

    if source is None:
        pano_path = output_dir / 'calibration_360.png'
        make_calibration_panorama(1024, 512).save(pano_path, format='PNG')
        scene = normalize_scene({
            'title': title or '360° 校准演示场景',
            'panorama': pano_path.name,
            'aspect': aspect or '9:16',
            'size': size or '1K',
        })
    else:
        src = Path(source).resolve()
        if not src.is_file():
            raise FileNotFoundError(f'找不到输入文件：{src}')
        if src.suffix.lower() == '.json':
            raw_scene = json.loads(src.read_text(encoding='utf-8'))
            scene = normalize_scene(raw_scene)
            if scene['panorama']:
                cand = (src.parent / scene['panorama']).resolve()
                if cand.is_file():
                    pano_path = cand
        else:
            pano_path = src
            scene = normalize_scene({
                'title': title or src.stem,
                'panorama': str(src),
                'aspect': aspect or '9:16',
                'size': size or '2K',
            })

    if aspect:
        scene['aspect'] = aspect
    if size:
        scene['size'] = size
    if title:
        scene['title'] = title
    if image_profile:
        scene['image_profile'] = image_profile

    pano_rel = scene['panorama']
    if pano_path is not None and pano_path.is_file():
        try:
            pano_rel = str(Path(pano_path).relative_to(output_dir))
        except ValueError:
            import os
            pano_rel = os.path.relpath(pano_path, output_dir)
        scene['panorama'] = pano_rel

    data_uri = _encode_preview_data_uri(pano_path, max_preview_width) if (embed_pano and pano_path and pano_path.is_file()) else ''

    scene_path = output_dir / 'scene.json'
    html_path = output_dir / 'stage.html'
    manifest_path = output_dir / 'manifest.json'

    scene_path.write_text(json.dumps(scene, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    html_path.write_text(build_stage_html(scene, data_uri), encoding='utf-8')

    written = {'scene': scene_path, 'html': html_path}
    if pano_rel:
        manifest = compile_scene_manifest(scene, pano_rel, image_profile=image_profile)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        written['manifest'] = manifest_path
    if source is None and pano_path is not None:
        written['panorama'] = pano_path
    return written
