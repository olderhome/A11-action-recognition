"""Background batch tester for the restored UCF101 video collection."""

from __future__ import annotations

import csv
import json
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

try:
    from .live_video import infer_once
except ImportError:
    from live_video import infer_once


PROJECT_ROOT = Path(__file__).resolve().parents[2]
VIDEO_ROOT = PROJECT_ROOT / 'mmaction2-main/data/ucf101/videos'
MANIFEST_ROOT = PROJECT_ROOT / 'results/data'
OUTPUT_ROOT = PROJECT_ROOT / 'outputs/dataset_batch'


def _write_json(path, payload):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding='utf-8')
    temporary.replace(path)


class DatasetBatchManager:
    def __init__(self, models):
        self.models = models
        self.lock = threading.Lock()
        self.job = None
        self.cancel_event = None
        self._info_cache = None

    def info(self):
        if self._info_cache is not None:
            return dict(self._info_cache)
        class_dirs = [path for path in VIDEO_ROOT.iterdir() if path.is_dir()]
        video_count = sum(
            1 for _ in VIDEO_ROOT.rglob('*.avi'))
        test_rows = 0
        test_list = MANIFEST_ROOT / 'ucf101_split1_test.csv'
        if test_list.exists():
            with test_list.open(encoding='utf-8') as handle:
                test_rows = sum(1 for _ in csv.DictReader(handle))
        self._info_cache = {
            'available': VIDEO_ROOT.exists(),
            'video_root': str(VIDEO_ROOT),
            'classes': len(class_dirs),
            'videos': video_count,
            'official_test_videos': test_rows,
            'sources': [
                {
                    'id': 'test',
                    'name': 'UCF101 官方测试集',
                    'count': test_rows,
                },
                {
                    'id': 'all',
                    'name': '完整 UCF101 视频集',
                    'count': video_count,
                },
            ],
        }
        return dict(self._info_cache)

    def _load_items(self, source):
        if source == 'test':
            manifest = MANIFEST_ROOT / 'ucf101_split1_test.csv'
            if not manifest.exists():
                raise FileNotFoundError(manifest)
            items = []
            with manifest.open(encoding='utf-8') as handle:
                for row in csv.DictReader(handle):
                    relative = Path(row['path'])
                    absolute = VIDEO_ROOT / relative
                    if absolute.exists():
                        items.append({
                            'path': absolute,
                            'relative': relative.as_posix(),
                            'class_name': row['class_name'],
                            'group': row.get('group', ''),
                        })
            return items
        if source == 'all':
            return [
                {
                    'path': absolute,
                    'relative': absolute.relative_to(VIDEO_ROOT).as_posix(),
                    'class_name': absolute.parent.name,
                    'group': '',
                }
                for absolute in sorted(VIDEO_ROOT.rglob('*.avi'))
            ]
        raise ValueError(f'Unknown dataset source: {source}')

    def start(self, source, limit):
        with self.lock:
            if self.job and self.job['status'] in {
                    'running', 'cancelling'}:
                raise RuntimeError('A dataset batch test is already running.')
            items = self._load_items(source)
            if not items:
                raise RuntimeError('No dataset videos were found.')
            limit = int(limit or 0)
            selected = items if limit <= 0 else items[:limit]
            selected = selected[:len(items)]
            if not selected:
                raise RuntimeError('The requested batch has no videos.')
            job_id = datetime.now().strftime('%Y%m%d_%H%M%S_') + uuid.uuid4(
            ).hex[:6]
            output_dir = OUTPUT_ROOT / job_id
            output_dir.mkdir(parents=True, exist_ok=False)
            self.cancel_event = threading.Event()
            self.job = {
                'job_id': job_id,
                'status': 'running',
                'source': source,
                'requested_limit': limit,
                'total': len(selected),
                'completed': 0,
                'failures': 0,
                'started_at': datetime.now().isoformat(timespec='seconds'),
                'finished_at': None,
                'current': None,
                'output_dir': str(output_dir),
                'agreements': 0,
                'confidence_sum': {'tsn_2d': 0.0, 'r2plus1d_3d': 0.0},
                'latency_sum': {'tsn_2d': 0.0, 'r2plus1d_3d': 0.0},
                'recent': [],
                'last_error': None,
            }
            event = self.cancel_event
            worker = threading.Thread(
                target=self._run,
                args=(self.job, selected, event, output_dir),
                name=f'a11-dataset-{job_id}',
                daemon=True,
            )
            initial = self._public_job(self.job)
            worker.start()
            return initial

    def _run(self, job, items, event, output_dir):
        results_path = output_dir / 'results.csv'
        fields = [
            'index',
            'relative_path',
            'class_name',
            'group',
            'tsn_top1',
            'tsn_confidence',
            'tsn_seconds',
            'r2plus1d_top1',
            'r2plus1d_confidence',
            'r2plus1d_seconds',
            'agreement',
        ]
        try:
            self.models.ensure_loaded()
            with results_path.open(
                    'w', newline='', encoding='utf-8') as output_csv:
                writer = csv.DictWriter(output_csv, fieldnames=fields)
                writer.writeheader()
                for index, item in enumerate(items, start=1):
                    if event.is_set():
                        with self.lock:
                            job['status'] = 'cancelled'
                            job['finished_at'] = datetime.now().isoformat(
                                timespec='seconds')
                            job['current'] = None
                        _write_json(output_dir / 'status.json', self._summary(job))
                        return

                    with self.lock:
                        job['current'] = {
                            'index': index,
                            'relative_path': item['relative'],
                            'class_name': item['class_name'],
                        }
                    started = time.perf_counter()
                    try:
                        tsn, tsn_seconds = infer_once(
                            self.models, 'tsn_2d', item['path'])
                        r3d, r3d_seconds = infer_once(
                            self.models, 'r2plus1d_3d', item['path'])
                        agreement = (
                            tsn[0]['label'] == r3d[0]['label'])
                        row = {
                            'index': index,
                            'relative_path': item['relative'],
                            'class_name': item['class_name'],
                            'group': item['group'],
                            'tsn_top1': tsn[0]['label'],
                            'tsn_confidence': f'{tsn[0]["score"]:.8f}',
                            'tsn_seconds': f'{tsn_seconds:.6f}',
                            'r2plus1d_top1': r3d[0]['label'],
                            'r2plus1d_confidence': f'{r3d[0]["score"]:.8f}',
                            'r2plus1d_seconds': f'{r3d_seconds:.6f}',
                            'agreement': str(agreement).lower(),
                        }
                        writer.writerow(row)
                        output_csv.flush()
                        with self.lock:
                            job['completed'] += 1
                            job['agreements'] += int(agreement)
                            job['confidence_sum']['tsn_2d'] += tsn[0]['score']
                            job['confidence_sum']['r2plus1d_3d'] += (
                                r3d[0]['score'])
                            job['latency_sum']['tsn_2d'] += tsn_seconds
                            job['latency_sum']['r2plus1d_3d'] += r3d_seconds
                            job['recent'].insert(0, {
                                'index': index,
                                'relative_path': item['relative'],
                                'class_name': item['class_name'],
                                'tsn_top1': tsn[0]['label'],
                                'tsn_confidence': tsn[0]['score'],
                                'r2plus1d_top1': r3d[0]['label'],
                                'r2plus1d_confidence': r3d[0]['score'],
                                'agreement': agreement,
                                'item_seconds': time.perf_counter() - started,
                            })
                            job['recent'] = job['recent'][:20]
                    except Exception as error:
                        with self.lock:
                            job['completed'] += 1
                            job['failures'] += 1
                            job['last_error'] = (
                                f'{item["relative"]}: {error}')
                    if index % 5 == 0 or index == len(items):
                        _write_json(
                            output_dir / 'status.json',
                            self._summary(job))

            with self.lock:
                job['status'] = (
                    'completed' if job['failures'] == 0 else 'completed_with_errors')
                job['finished_at'] = datetime.now().isoformat(
                    timespec='seconds')
                job['current'] = None
                summary = self._summary(job)
            _write_json(output_dir / 'summary.json', summary)
            _write_json(output_dir / 'status.json', summary)
        except Exception as error:
            with self.lock:
                job['status'] = 'failed'
                job['last_error'] = f'{type(error).__name__}: {error}'
                job['finished_at'] = datetime.now().isoformat(
                    timespec='seconds')
                summary = self._summary(job)
            _write_json(output_dir / 'status.json', summary)

    def cancel(self, job_id=None):
        with self.lock:
            if not self.job:
                raise RuntimeError('No dataset batch job exists.')
            if job_id and self.job['job_id'] != job_id:
                raise RuntimeError('The requested job is not current.')
            if self.job['status'] not in {'running', 'cancelling'}:
                return self._public_job(self.job)
            self.job['status'] = 'cancelling'
            if self.cancel_event:
                self.cancel_event.set()
            return self._public_job(self.job)

    def _public_job(self, job):
        copy = json.loads(json.dumps(job, ensure_ascii=False))
        return self._summary(copy)

    @staticmethod
    def _summary(job):
        completed = job['completed']
        denominator = max(completed, 1)
        total = max(job['total'], 1)
        return {
            **job,
            'progress_percent': round(completed / total * 100, 2),
            'agreement_percent': (
                round(job['agreements'] / denominator * 100, 2)
                if completed else None),
            'mean_tsn_confidence': (
                job['confidence_sum']['tsn_2d'] / denominator
                if completed else None),
            'mean_r2plus1d_confidence': (
                job['confidence_sum']['r2plus1d_3d'] / denominator
                if completed else None),
            'mean_tsn_seconds': (
                job['latency_sum']['tsn_2d'] / denominator
                if completed else None),
            'mean_r2plus1d_seconds': (
                job['latency_sum']['r2plus1d_3d'] / denominator
                if completed else None),
        }

    def status(self, job_id=None):
        with self.lock:
            if not self.job:
                return {
                    'job_id': None,
                    'status': 'idle',
                    'total': 0,
                    'completed': 0,
                    'failures': 0,
                    'progress_percent': 0,
                    'recent': [],
                }
            if job_id and self.job['job_id'] != job_id:
                raise RuntimeError('The requested job is not current.')
            return self._public_job(self.job)
