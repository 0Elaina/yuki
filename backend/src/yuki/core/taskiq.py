import taskiq_fastapi
from taskiq import TaskiqScheduler
from taskiq.schedule_sources import LabelScheduleSource
from taskiq_redis import RedisAsyncResultBackend, RedisStreamBroker

from yuki.core.config import get_settings

_RESULT_TTL_SECONDS = 3600
_STREAM_MAXLEN = 10_000

_settings = get_settings()
_stream_name = f"{_settings.redis_key_prefix}taskiq"
_group_name = f"{_settings.redis_key_prefix}workers"

result_backend: RedisAsyncResultBackend[object] = RedisAsyncResultBackend(
    redis_url=_settings.redis_url,
    result_ex_time=_RESULT_TTL_SECONDS,
    prefix_str=f"{_settings.redis_key_prefix}taskiq_result",
)

broker = RedisStreamBroker(
    url=_settings.redis_url,
    queue_name=_stream_name,
    consumer_group_name=_group_name,
    maxlen=_STREAM_MAXLEN,
    approximate=True,
).with_result_backend(result_backend)

scheduler = TaskiqScheduler(
    broker=broker,
    sources=[LabelScheduleSource(broker)],
)

# 绑定 FastAPI 应用实例以便 Worker 侧按需复用依赖, 避免重复实例化
taskiq_fastapi.init(broker, "yuki.main:app")
