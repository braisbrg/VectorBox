"""Redis-based task progress store for background job tracking."""
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Dict, Optional
from redis import asyncio as aioredis

logger = logging.getLogger(__name__)


class TaskStore:
    TASK_PREFIX = "task:"
    EXPIRY_SECONDS = 3600

    def __init__(self):
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        self._redis = None

    async def _get_redis(self) -> aioredis.Redis:
        if self._redis is None:
            from services.cache_service import get_shared_redis
            self._redis = get_shared_redis(self.redis_url)
        return self._redis

    def generate_task_id(self) -> str:
        return str(uuid.uuid4())

    async def create_task(self, task_id: str, total_steps: int = 100, step: str = "Initializing...", user_id: int = None) -> None:
        redis = await self._get_redis()
        now = datetime.now(timezone.utc).isoformat()
        data = {
            "task_id": task_id, "status": "pending", "progress": 0, "total_steps": total_steps,
            "step": step, "user_id": user_id, "created_at": now, "updated_at": now,
        }
        await redis.setex(f"{self.TASK_PREFIX}{task_id}", self.EXPIRY_SECONDS, json.dumps(data))
        logger.info(f"Created task: {task_id} for user {user_id}")

    async def update_progress(self, task_id: str, progress: int, step: str = None, status: str = "processing") -> None:
        redis = await self._get_redis()
        key = f"{self.TASK_PREFIX}{task_id}"
        if existing := await redis.get(key):
            data = json.loads(existing)
            data["progress"] = min(progress, 100)
            data["status"] = status
            data["updated_at"] = datetime.now(timezone.utc).isoformat()
            if step:
                data["step"] = step
            await redis.setex(key, self.EXPIRY_SECONDS, json.dumps(data))

    async def complete_task(self, task_id: str, step: str = "Complete!") -> None:
        await self.update_progress(task_id, 100, step, status="completed")
        logger.info(f"Completed task: {task_id}")

    async def fail_task(self, task_id: str, error: str = "Task failed") -> None:
        redis = await self._get_redis()
        key = f"{self.TASK_PREFIX}{task_id}"
        if existing := await redis.get(key):
            data = json.loads(existing)
            data["status"], data["step"], data["updated_at"] = "failed", error, datetime.now(timezone.utc).isoformat()
            await redis.setex(key, self.EXPIRY_SECONDS, json.dumps(data))
        logger.error(f"Failed task {task_id}: {error}")

    async def get_status(self, task_id: str) -> Optional[Dict]:
        data = await (await self._get_redis()).get(f"{self.TASK_PREFIX}{task_id}")
        return json.loads(data) if data else None


_task_store = None


def get_task_store() -> TaskStore:
    global _task_store
    if _task_store is None:
        _task_store = TaskStore()
    return _task_store
