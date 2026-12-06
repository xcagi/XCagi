"""Performance monitoring utilities.
性能监控器

提供全面的性能监控和指标收集：
- API 响应时间监控
- 内存使用监控
- 函数执行计时
- 性能瓶颈检测
- 告警机制
- Prometheus 指标导出
"""

import functools
import logging
import os
import sys
import time
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

logger = logging.getLogger(__name__)

PERFORMANCE_HISTORY_SIZE = int(os.environ.get("XCAGI_PERF_HISTORY_SIZE", "1000"))
SLOW_API_THRESHOLD_MS = float(os.environ.get("XCAGI_SLOW_API_THRESHOLD", "1000"))
MEMORY_WARNING_MB = int(os.environ.get("XCAGI_MEMORY_WARNING", "512"))


@dataclass
class PerformanceMetric:
    """性能指标"""

    name: str
    duration_ms: float
    timestamp: float = field(default_factory=time.time)
    success: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class APIMetric:
    """API 指标"""

    endpoint: str
    method: str
    status_code: int
    duration_ms: float
    timestamp: float = field(default_factory=time.time)
    user_id: str | None = None
    ip: str | None = None


@dataclass
class MemorySnapshot:
    """内存快照"""

    timestamp: float
    rss_mb: float
    vms_mb: float
    percent: float
    cache_objects: int = 0


@dataclass
class PerformanceAlert:
    """性能告警"""

    level: str  # warning, critical
    metric_type: str
    message: str
    value: float
    threshold: float
    timestamp: float = field(default_factory=time.time)


class PerformanceMonitor:
    """
    性能监控器

    功能：
    - 实时性能指标收集
    - 历史数据存储
    - 自动告警
    - 统计分析
    - Prometheus 格式导出
    """

    def __init__(self, history_size: int = PERFORMANCE_HISTORY_SIZE):
        self._history_size = history_size
        self._metrics: deque[PerformanceMetric] = deque(maxlen=history_size)
        self._api_metrics: deque[APIMetric] = deque(maxlen=history_size)
        self._alerts: deque[PerformanceAlert] = deque(maxlen=100)
        self._memory_history: deque[MemorySnapshot] = deque(maxlen=3600)
        self._lock = Lock()
        self._function_timers: dict[str, list[float]] = {}
        self._slow_api_threshold = SLOW_API_THRESHOLD_MS
        self._duration_totals: dict[tuple[str, bool] | None, tuple[int, float]] = {}
        self._request_totals: dict[tuple[str, str] | None, int] = {}

    def record_metric(
        self, name: str, duration_ms: float, success: bool = True, **metadata
    ) -> None:
        """记录性能指标"""
        metric = PerformanceMetric(
            name=name, duration_ms=duration_ms, success=success, metadata=metadata
        )

        with self._lock:
            self._metrics.append(metric)
            key: tuple[str, bool] | None = (name, success)
            if key not in self._duration_totals and len(self._duration_totals) >= self._history_size:
                key = None
            count, total = self._duration_totals.get(key, (0, 0.0))
            self._duration_totals[key] = (count + 1, total + duration_ms / 1000)

        if not success or duration_ms > self._slow_api_threshold:
            logger.warning(f"性能异常 [{name}]: {duration_ms:.2f}ms")

    def record_api_call(
        self,
        endpoint: str,
        method: str,
        status_code: int,
        duration_ms: float,
        user_id: str | None = None,
        ip: str | None = None,
    ) -> None:
        """记录 API 调用"""
        api_metric = APIMetric(
            endpoint=endpoint,
            method=method,
            status_code=status_code,
            duration_ms=duration_ms,
            user_id=user_id,
            ip=ip,
        )

        with self._lock:
            self._api_metrics.append(api_metric)
            key: tuple[str, str] | None = (method, endpoint)
            if key not in self._request_totals and len(self._request_totals) >= self._history_size:
                key = None
            self._request_totals[key] = self._request_totals.get(key, 0) + 1

        if duration_ms > self._slow_api_threshold:
            alert = PerformanceAlert(
                level="warning",
                metric_type="slow_api",
                message=f"慢API: {method} {endpoint}",
                value=duration_ms,
                threshold=self._slow_api_threshold,
            )
            self._add_alert(alert)

    def record_memory(self) -> MemorySnapshot:
        """记录内存使用情况"""
        try:
            import psutil

            process = psutil.Process(os.getpid())
            mem_info = process.memory_info()

            snapshot = MemorySnapshot(
                timestamp=time.time(),
                rss_mb=mem_info.rss / (1024 * 1024),
                vms_mb=mem_info.vms / (1024 * 1024),
                percent=process.memory_percent(),
            )

            with self._lock:
                self._memory_history.append(snapshot)

            if snapshot.rss_mb > MEMORY_WARNING_MB:
                alert = PerformanceAlert(
                    level="warning",
                    metric_type="high_memory",
                    message=f"内存使用过高: {snapshot.rss_mb:.1f}MB",
                    value=snapshot.rss_mb,
                    threshold=MEMORY_WARNING_MB,
                )
                self._add_alert(alert)

            return snapshot

        except ImportError:
            return MemorySnapshot(timestamp=time.time(), rss_mb=0, vms_mb=0, percent=0)

    def _add_alert(self, alert: PerformanceAlert) -> None:
        """添加告警"""
        with self._lock:
            self._alerts.append(alert)

        log_func = logger.warning if alert.level == "warning" else logger.critical
        log_func(
            f"[{alert.level.upper()}] {alert.message}: {alert.value:.2f} (阈值: {alert.threshold})"
        )

    @contextmanager
    def track(self, name: str, **metadata):
        """
        性能跟踪上下文管理器

        用法：
            with monitor.track("database_query"):
                result = db.session.query(...)
        """
        start_time = time.perf_counter()
        succeeded = False

        try:
            yield
            succeeded = True
        finally:
            if not succeeded and (error := sys.exception()) is not None:
                metadata["error"] = str(error)
            duration_ms = (time.perf_counter() - start_time) * 1000
            self.record_metric(name, duration_ms, success=succeeded, **metadata)

    def timer(self, name: str | None = None, include_args: bool = False):
        """
        计时装饰器

        用法：
            @monitor.timer("expensive_function")
            def my_function():
                ...
        """

        def decorator(func: Callable) -> Callable:
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                metric_name = name or f"{func.__module__}.{func.__name__}"
                if include_args:
                    metric_name = f"{metric_name}:{str(args)[:50]}"

                with self.track(metric_name):
                    return func(*args, **kwargs)

            return wrapper

        return decorator

    def api_timer(self):
        """
        API 计时装饰器：无全局 HTTP 上下文时按函数名记录同步调用耗时。
        """

        def decorator(func: Callable) -> Callable:
            @functools.wraps(func)
            def wrapper(*args, **kwargs):
                start_time = time.perf_counter()
                status_code = 500
                try:
                    result = func(*args, **kwargs)
                    status_code = 200
                    return result
                finally:
                    duration_ms = (time.perf_counter() - start_time) * 1000
                    self.record_api_call(
                        endpoint=func.__name__,
                        method="SYNC",
                        status_code=status_code,
                        duration_ms=duration_ms,
                        ip=None,
                    )

            return wrapper

        return decorator

    def get_metrics_summary(self, minutes: int = 5) -> dict[str, Any]:
        """获取指标摘要（最近 N 分钟）"""
        cutoff = time.time() - (minutes * 60)

        recent_metrics = [m for m in self._metrics if m.timestamp >= cutoff]
        recent_api = [a for a in self._api_metrics if a.timestamp >= cutoff]

        if not recent_metrics and not recent_api:
            return {"message": "暂无数据"}

        durations = [m.duration_ms for m in recent_metrics]
        api_durations = [a.duration_ms for a in recent_api]

        summary = {
            "period_minutes": minutes,
            "total_calls": len(recent_metrics) + len(recent_api),
            "avg_duration_ms": round(sum(durations) / len(durations), 3) if durations else 0,
            "max_duration_ms": round(max(durations), 3) if durations else 0,
            "min_duration_ms": round(min(durations), 3) if durations else 0,
            "p95_duration_ms": (
                round(sorted(durations)[int(len(durations) * 0.95)], 3)
                if len(durations) > 20
                else 0
            ),
            "p99_duration_ms": (
                round(sorted(durations)[int(len(durations) * 0.99)], 3)
                if len(durations) > 100
                else 0
            ),
            "success_rate": (
                round(sum(1 for m in recent_metrics if m.success) / len(recent_metrics) * 100, 2)
                if recent_metrics
                else 100
            ),
            "api_stats": {
                "total": len(recent_api),
                "avg_ms": round(sum(api_durations) / len(api_durations), 3) if api_durations else 0,
                "slow_count": sum(
                    1 for a in recent_api if a.duration_ms > self._slow_api_threshold
                ),
                "error_4xx": sum(1 for a in recent_api if 400 <= a.status_code < 500),
                "error_5xx": sum(1 for a in recent_api if a.status_code >= 500),
            },
            "top_slow_endpoints": self._get_top_slow_endpoints(recent_api, limit=10),
            "active_alerts": len([a for a in self._alerts if a.timestamp >= cutoff]),
        }

        latest_memory = list(self._memory_history)[-1] if self._memory_history else None
        if latest_memory:
            summary["memory"] = {
                "rss_mb": round(latest_memory.rss_mb, 2),
                "vms_mb": round(latest_memory.vms_mb, 2),
                "percent": round(latest_memory.percent, 2),
            }

        return summary

    def _get_top_slow_endpoints(self, api_list: list[APIMetric], limit: int = 10) -> list[dict]:
        """获取最慢的端点"""
        endpoint_times: dict[str, list[float]] = {}

        for api in api_list:
            key = f"{api.method} {api.endpoint}"
            if key not in endpoint_times:
                endpoint_times[key] = []
            endpoint_times[key].append(api.duration_ms)

        sorted_endpoints = sorted(
            endpoint_times.items(), key=lambda x: sum(x[1]) / len(x[1]), reverse=True
        )[:limit]

        return [
            {
                "endpoint": ep,
                "avg_ms": round(sum(times) / len(times), 2),
                "count": len(times),
                "max_ms": round(max(times), 2),
            }
            for ep, times in sorted_endpoints
        ]

    def get_prometheus_metrics(self) -> str:
        """Export lifetime totals for this monitor, reset on restart or explicit clear_history."""
        # Keep the standalone monitor usable in installations without server extras.
        def escape(value: str) -> str:
            return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')

        with self._lock:
            durations = self._duration_totals.copy()
            requests = self._request_totals.copy()

        lines = [
            "# HELP xcagi_request_duration_seconds Request duration in seconds",
            "# TYPE xcagi_request_duration_seconds summary",
        ]
        for key, (count, total) in durations.items():
            labels = 'overflow="true"' if key is None else (
                f'name="{escape(key[0])}",success="{str(key[1]).lower()}"'
            )
            lines.append(f"xcagi_request_duration_seconds_count{{{labels}}} {count}")
            lines.append(f"xcagi_request_duration_seconds_sum{{{labels}}} {total}")
        lines.extend([
            "# HELP xcagi_api_requests_total Total API requests",
            "# TYPE xcagi_api_requests_total counter",
        ])
        for key, count in requests.items():
            labels = 'overflow="true"' if key is None else (
                f'method="{escape(key[0])}",endpoint="{escape(key[1])}"'
            )
            lines.append(f"xcagi_api_requests_total{{{labels}}} {count}")
        return "\n".join(lines) + "\n"

    def get_alerts(self, level: str | None = None, limit: int = 20) -> list[dict]:
        """获取告警列表"""
        alerts = list(self._alerts)

        if level:
            alerts = [a for a in alerts if a.level == level]

        return [
            {
                "level": a.level,
                "type": a.metric_type,
                "message": a.message,
                "value": round(a.value, 3),
                "threshold": a.threshold,
                "timestamp": a.timestamp,
            }
            for a in alerts[-limit:]
        ]

    def clear_history(self) -> None:
        """清除历史数据"""
        with self._lock:
            self._metrics.clear()
            self._api_metrics.clear()
            self._duration_totals.clear()
            self._request_totals.clear()
            self._alerts.clear()


_performance_monitor_instance: PerformanceMonitor | None = None


def get_performance_monitor() -> PerformanceMonitor:
    """获取性能监控器单例"""
    global _performance_monitor_instance
    if _performance_monitor_instance is None:
        _performance_monitor_instance = PerformanceMonitor()
    return _performance_monitor_instance


def performance_timer(name: str | None = None):
    """性能计时装饰器（快捷方式）"""
    monitor = get_performance_monitor()
    return monitor.timer(name=name)
