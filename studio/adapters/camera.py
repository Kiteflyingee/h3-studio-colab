"""本地 CPU 360° 全景机位切片与多人骨骼占位适配器（零 GPU / 零权重）。"""
from pathlib import Path
from ..camera_stage import render_camera_project
from ..contracts import JobResult
from ..media import artifact

LOCAL = True
GPU = False


def run_local(job, staged, context):
    pano = Path(staged['panorama']['path'])
    saved, primary_index, info = render_camera_project(pano, job, context.output_dir)
    artifacts = []
    for role, path in saved:
        item = artifact(path)
        item.metadata['role'] = role
        artifacts.append(item)
    return JobResult(job['id'], 'done', artifacts, primary_index=primary_index, metadata={'camera_project': info})
