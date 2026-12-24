"""Live GPU and PyTorch training-memory sampling."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
NVIDIA_SMI = shutil.which('nvidia-smi')
CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _run_nvidia(args):
    if not NVIDIA_SMI:
        return []
    completed = subprocess.run(
        [NVIDIA_SMI, *args],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=5,
        check=False,
        creationflags=CREATE_NO_WINDOW,
    )
    if completed.returncode != 0:
        return []
    return [
        [cell.strip() for cell in line.split(',')]
        for line in completed.stdout.splitlines()
        if line.strip()
    ]


def gpu_snapshot():
    rows = _run_nvidia([
        '--query-gpu=memory.used,memory.total,utilization.gpu,'
        'temperature.gpu,power.draw',
        '--format=csv,noheader,nounits',
    ])
    if not rows or len(rows[0]) < 5:
        return {
            'available': False,
            'used_mib': 0.0,
            'total_mib': 0.0,
            'utilization_percent': 0.0,
            'temperature_c': None,
            'power_w': None,
        }
    row = rows[0]
    return {
        'available': True,
        'used_mib': _number(row[0]),
        'total_mib': _number(row[1]),
        'utilization_percent': _number(row[2]),
        'temperature_c': _number(row[3]),
        'power_w': _number(row[4]),
    }


def process_snapshot():
    rows = _run_nvidia([
        '--query-compute-apps=pid,process_name,used_gpu_memory',
        '--format=csv,noheader,nounits',
    ])
    processes = []
    for row in rows:
        if len(row) < 3 or 'no running processes' in ' '.join(row).lower():
            continue
        pid = row[0]
        processes.append({
            'pid': pid,
            'name': Path(row[1]).name,
            'path': row[1],
            'used_mib': _number(row[2]) or 0.0,
        })
    return processes


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None


def latest_training_state():
    live_files = (
        list((PROJECT_ROOT / 'results/runs').glob('*/memory_live.json'))
        + list((PROJECT_ROOT / 'outputs').glob('**/memory_live.json'))
    )
    if live_files:
        latest = max(live_files, key=lambda path: path.stat().st_mtime)
        data = _read_json(latest)
        if data:
            age = max(0.0, time.time() - latest.stat().st_mtime)
            job_status = data.get('status')
            is_running = (
                job_status in {'starting', 'running'}
                if job_status is not None
                else age <= 30.0)
            return {
                'available': True,
                'mode': 'live' if is_running else 'history',
                'stale': age > 30.0 or not is_running,
                'age_seconds': age,
                'run_dir': str(latest.parent),
                **data,
            }

    history_files = (
        list((PROJECT_ROOT / 'results/runs').glob('*/history.json'))
        + list((PROJECT_ROOT / 'outputs').glob('**/history.json'))
    )
    for history_path in sorted(
            history_files, key=lambda path: path.stat().st_mtime, reverse=True):
        history = _read_json(history_path)
        if not history:
            continue
        last = history[-1]
        return {
            'available': True,
            'mode': 'history',
            'stale': True,
            'age_seconds': max(
                0.0, time.time() - history_path.stat().st_mtime),
            'run_dir': str(history_path.parent),
            'timestamp': history_path.stat().st_mtime,
            'epoch': last.get('epoch'),
            'step': None,
            'model': history_path.parent.name,
            'allocated_mib': last.get('train_max_memory_allocated_mib'),
            'reserved_mib': last.get('train_max_memory_reserved_mib'),
            'max_allocated_mib': last.get(
                'train_max_memory_allocated_mib'),
            'max_reserved_mib': last.get('train_max_memory_reserved_mib'),
            'budget_mib': 2048.0,
        }
    return {
        'available': False,
        'mode': 'idle',
        'stale': True,
        'age_seconds': None,
    }


class MemorySampler:
    def __init__(self, max_samples=240):
        self.samples = deque(maxlen=max_samples)
        self.lock = threading.Lock()

    def snapshot(self):
        gpu = gpu_snapshot()
        processes = process_snapshot()
        training = latest_training_state()
        sample = {
            'time': datetime.now().isoformat(timespec='seconds'),
            'epoch_seconds': time.time(),
            'gpu_used_mib': gpu.get('used_mib'),
            'gpu_utilization_percent': gpu.get('utilization_percent'),
            'allocated_mib': training.get('allocated_mib'),
            'reserved_mib': training.get('reserved_mib'),
            'max_allocated_mib': training.get('max_allocated_mib'),
            'max_reserved_mib': training.get('max_reserved_mib'),
            'budget_mib': training.get('budget_mib', 2048.0),
        }
        with self.lock:
            self.samples.append(sample)
            history = list(self.samples)
        return {
            'gpu': gpu,
            'processes': processes,
            'training': training,
            'samples': history,
        }
