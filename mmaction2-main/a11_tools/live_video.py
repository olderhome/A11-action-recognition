"""Sliding-window live video inference for browser MJPEG playback."""

from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import torch

from mmaction.apis import inference_recognizer


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CLIP_ROOT = PROJECT_ROOT / 'outputs/live_video_clips'

ROUTE_STYLE = {
    'tsn_2d': {
        'title': 'TSN ResNet-50  |  2D temporal aggregation',
        'color': (165, 183, 55),
    },
    'r2plus1d_3d': {
        'title': 'R(2+1)D-34  |  lightweight 3D',
        'color': (59, 142, 223),
    },
}


def infer_once(models, route_key, clip_path):
    """Run one inference pass without the three-run benchmark loop."""
    model = models.models[route_key]
    with models.inference_lock:
        if models.device.startswith('cuda'):
            torch.cuda.synchronize()
        started = time.perf_counter()
        result = inference_recognizer(model, str(clip_path))
        if models.device.startswith('cuda'):
            torch.cuda.synchronize()
        elapsed = time.perf_counter() - started
    scores = result.pred_score.detach().float().cpu().numpy()
    order = np.argsort(-scores)[:5]
    predictions = [
        {
            'label': models.labels[int(index)],
            'score': float(scores[int(index)]),
        }
        for index in order
    ]
    return predictions, elapsed


def write_clip(frames, output_path, fps):
    """Write a rolling window to a temporary MJPG AVI."""
    height, width = frames[0].shape[:2]
    writer = cv2.VideoWriter(
        str(output_path),
        cv2.VideoWriter_fourcc(*'MJPG'),
        fps,
        (width, height),
    )
    if not writer.isOpened():
        raise RuntimeError(f'Unable to create temporary clip: {output_path}')
    try:
        for frame in frames:
            writer.write(frame)
    finally:
        writer.release()


def memory_values(models):
    if not models.device.startswith('cuda'):
        return 0.0, 0.0
    allocated = torch.cuda.memory_allocated() / (1024**2)
    peak = torch.cuda.max_memory_allocated() / (1024**2)
    return allocated, peak


def resize_for_display(frame, target_width=960):
    """Upscale tiny clips and downscale large clips to one recording width."""
    height, width = frame.shape[:2]
    if width == target_width:
        return frame
    scale = target_width / width
    interpolation = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
    return cv2.resize(
        frame,
        (target_width, max(1, round(height * scale))),
        interpolation=interpolation,
    )


def _fit_scale(text, max_width, preferred_scale, thickness=1):
    scale = preferred_scale
    while scale > 0.35:
        size, _ = cv2.getTextSize(
            text, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)
        if size[0] <= max_width:
            break
        scale *= 0.92
    return scale


def annotate_live_frame(
        frame,
        latest,
        status,
        position,
        total_frames,
        window_frames,
        interval_seconds,
        allocated_mib,
        peak_mib):
    """Place inference information in a right sidebar without covering video."""
    height, video_width = frame.shape[:2]
    sidebar_width = 430
    canvas = np.full(
        (height, video_width + sidebar_width, 3),
        (14, 18, 21),
        dtype=np.uint8)
    canvas[:, :video_width] = frame
    panel_x = video_width + 2
    cv2.line(
        canvas,
        (video_width, 0),
        (video_width, height),
        (66, 76, 82),
        2,
    )

    inner_x = panel_x + 18
    inner_width = sidebar_width - 36
    cv2.putText(
        canvas, 'LIVE SLIDING-WINDOW INFERENCE', (inner_x, 32),
        cv2.FONT_HERSHEY_SIMPLEX, 0.57, (220, 226, 229), 1, cv2.LINE_AA)
    cv2.putText(
        canvas,
        f'{window_frames}-frame window  |  refresh {interval_seconds:.1f}s',
        (inner_x, 55),
        cv2.FONT_HERSHEY_SIMPLEX, 0.43, (153, 163, 170), 1, cv2.LINE_AA)

    card_top = 68
    footer_height = 108
    gap = 12
    card_height = (height - card_top - footer_height - gap - 8) // 2
    card_height = max(150, card_height)

    for index, route_key in enumerate(('tsn_2d', 'r2plus1d_3d')):
        style = ROUTE_STYLE[route_key]
        color = style['color']
        top = card_top + index * (card_height + gap)
        bottom = min(height - footer_height, top + card_height)
        cv2.rectangle(
            canvas, (inner_x, top), (inner_x + inner_width, bottom),
            (26, 32, 37), -1)
        cv2.rectangle(
            canvas, (inner_x, top), (inner_x + inner_width, bottom),
            color, 1)
        cv2.rectangle(
            canvas, (inner_x, top), (inner_x + 5, bottom), color, -1)

        text_x = inner_x + 16
        available = inner_width - 26
        title = style['title']
        scale = _fit_scale(title, available, 0.48)
        cv2.putText(
            canvas, title, (text_x, top + 27),
            cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)

        route = latest.get(route_key)
        if route is None:
            cv2.putText(
                canvas, 'Analyzing...', (text_x, top + 73),
                cv2.FONT_HERSHEY_SIMPLEX, 0.72,
                (230, 233, 235), 2, cv2.LINE_AA)
            cv2.putText(
                canvas, 'Collecting the first complete window', (text_x, top + 105),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42,
                (164, 173, 179), 1, cv2.LINE_AA)
            continue

        top1 = route['top5'][0]
        label = top1['label'].encode('ascii', 'ignore').decode() or 'unknown'
        scale = _fit_scale(label, available, 0.72, thickness=2)
        cv2.putText(
            canvas, label, (text_x, top + 72),
            cv2.FONT_HERSHEY_SIMPLEX, scale,
            (246, 247, 248), 2, cv2.LINE_AA)
        cv2.putText(
            canvas, f'{top1["score"] * 100:.1f}% confidence',
            (text_x, top + 106),
            cv2.FONT_HERSHEY_SIMPLEX, 0.64, color, 2, cv2.LINE_AA)

        next_text = '   '.join(
            f'{item["label"]} {item["score"] * 100:.1f}%'
            for item in route['top5'][1:3]
        )
        next_text = next_text[:48]
        next_scale = _fit_scale(next_text, available, 0.42)
        cv2.putText(
            canvas, next_text, (text_x, top + 137),
            cv2.FONT_HERSHEY_SIMPLEX, next_scale,
            (174, 182, 187), 1, cv2.LINE_AA)
        cv2.putText(
            canvas,
            f'Inference {route["elapsed_seconds"]:.2f}s'
            f'  |  window #{route["sequence"]}',
            (text_x, top + 164),
            cv2.FONT_HERSHEY_SIMPLEX, 0.43,
            (182, 190, 195), 1, cv2.LINE_AA)

    footer_top = height - footer_height
    denominator = max(total_frames, 1)
    percentage = min(100.0, position / denominator * 100.0)
    footer_lines = [
        status,
        f'Playback  {percentage:.0f}%  |  GPU  {allocated_mib:.0f} MiB',
        f'Inference peak  {peak_mib:.0f} MiB',
    ]
    for number, text in enumerate(footer_lines):
        scale = 0.44 if number == 0 else 0.40
        text = text[:67]
        cv2.putText(
            canvas, text,
            (inner_x, footer_top + 28 + number * 27),
            cv2.FONT_HERSHEY_SIMPLEX, scale,
            (190, 198, 203) if number else (221, 226, 229),
            1, cv2.LINE_AA)
    return canvas


def _wait_worker(worker, stop_event):
    worker.join(timeout=5)
    if worker.is_alive():
        stop_event.set()
        worker.join(timeout=5)


def stream_mjpeg(
        models,
        video_path,
        loop=True,
        window_frames=64,
        interval_seconds=0.8,
        max_fps=25.0):
    """Yield browser-ready MJPEG frames while continuously inferring."""
    models.ensure_loaded()
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise RuntimeError(f'Unable to open video: {video_path}')

    source_fps = capture.get(cv2.CAP_PROP_FPS) or 25.0
    play_fps = min(max(source_fps, 8.0), max_fps)
    total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if total_frames > 0:
        window_frames = max(8, min(window_frames, total_frames))
    CLIP_ROOT.mkdir(parents=True, exist_ok=True)
    session_id = uuid.uuid4().hex[:10]
    clip_path = CLIP_ROOT / f'window_{session_id}.avi'

    stop_event = threading.Event()
    condition = threading.Condition()
    latest = {}
    pending = None
    sequence = 0
    allocated_mib, peak_mib = memory_values(models)

    def worker_loop():
        nonlocal latest, pending, allocated_mib, peak_mib
        while not stop_event.is_set():
            with condition:
                while pending is None and not stop_event.is_set():
                    condition.wait(timeout=0.2)
                job = pending
                pending = None
            if job is None:
                continue
            job_sequence, frames = job
            try:
                write_clip(frames, clip_path, play_fps)
                updated = {}
                for route_key in ('tsn_2d', 'r2plus1d_3d'):
                    predictions, elapsed = infer_once(
                        models, route_key, clip_path)
                    updated[route_key] = {
                        'top5': predictions,
                        'elapsed_seconds': elapsed,
                        'sequence': job_sequence,
                    }
                allocated_mib, peak_mib = memory_values(models)
                with condition:
                    latest = updated
            except Exception as error:
                with condition:
                    latest = {
                        'error': f'{type(error).__name__}: {error}',
                        'sequence': job_sequence,
                    }
            finally:
                try:
                    clip_path.unlink()
                except FileNotFoundError:
                    pass

    if models.device.startswith('cuda'):
        torch.cuda.reset_peak_memory_stats()
    worker = threading.Thread(
        target=worker_loop, name='a11-live-inference', daemon=True)
    worker.start()
    rolling = deque(maxlen=window_frames)
    next_inference_at = 0.0
    playback_started = time.perf_counter()
    rendered_frames = 0
    status = 'warming up'

    try:
        while True:
            ok, frame = capture.read()
            if not ok:
                if not loop:
                    status = 'finished'
                    break
                capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                playback_started = time.perf_counter()
                rendered_frames = 0
                status = 'restarting'
                continue

            display_frame = resize_for_display(frame)
            rolling.append(display_frame.copy())
            now = time.perf_counter()
            if len(rolling) == window_frames:
                with condition:
                    busy = pending is not None
                if not busy and now >= next_inference_at:
                    sequence += 1
                    with condition:
                        pending = (sequence, list(rolling))
                        condition.notify()
                    next_inference_at = now + interval_seconds
                    status = f'window {sequence} queued'
                elif now >= next_inference_at:
                    status = 'inference busy'
                else:
                    status = f'next refresh {next_inference_at - now:.1f}s'
            else:
                status = f'collecting {len(rolling)}/{window_frames} frames'

            with condition:
                current_latest = dict(latest)
                current_allocated = allocated_mib
                current_peak = peak_mib

            annotated = annotate_live_frame(
                display_frame,
                current_latest,
                status,
                rendered_frames,
                total_frames,
                window_frames,
                interval_seconds,
                current_allocated,
                current_peak,
            )
            encoded_ok, encoded = cv2.imencode(
                '.jpg', annotated,
                [int(cv2.IMWRITE_JPEG_QUALITY), 88])
            if not encoded_ok:
                continue
            payload = encoded.tobytes()
            yield (
                b'--frame\r\n'
                b'Content-Type: image/jpeg\r\n'
                b'Cache-Control: no-store\r\n'
                + f'Content-Length: {len(payload)}\r\n\r\n'.encode('ascii')
                + payload
                + b'\r\n'
            )
            rendered_frames += 1
            deadline = playback_started + rendered_frames / play_fps
            delay = deadline - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
    finally:
        stop_event.set()
        with condition:
            condition.notify_all()
        capture.release()
        _wait_worker(worker, stop_event)
        try:
            clip_path.unlink()
        except FileNotFoundError:
            pass
