"""通用 Idempotency-Key 幂等防重服务（覆盖生单、确认、核销、开票等关键写接口）"""
import hashlib
import json
from typing import Optional

from sqlalchemy import and_, select

from app.models.base import get_db
from app.models.idempotency import ApiIdempotencyRecord
from app.services._utils import run_async


def compute_request_hash(payload: dict) -> str:
    """对请求载荷执行规范化 JSON 序列化并计算 SHA-256 摘要哈希。"""
    canonical = json.dumps(payload or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _lookup_async(scope: str, key: str, req_hash: str) -> Optional[dict]:
    """异步查询幂等键记录，校验载荷哈希一致性并返回可重放响应。"""
    async with get_db() as session:
        rec = (
            await session.execute(
                select(ApiIdempotencyRecord).where(
                    and_(
                        ApiIdempotencyRecord.scope == scope,
                        ApiIdempotencyRecord.idempotency_key == key,
                    )
                )
            )
        ).scalar_one_or_none()
        if rec is None:
            return None
        if rec.request_hash != req_hash:
            raise ValueError("Idempotency-Key 已被用于不同的请求参数，请更换新的幂等键")
        return {
            "status_code": int(rec.status_code or 200),
            "body": json.loads(rec.response_json),
        }


async def _save_async(
    ledger_id: Optional[int],
    scope: str,
    key: str,
    req_hash: str,
    status_code: int,
    response_body: dict,
) -> None:
    """异步持久化接口幂等键、请求哈希与最终响应快照。"""
    async with get_db() as session:
        existing = (
            await session.execute(
                select(ApiIdempotencyRecord.id).where(
                    and_(
                        ApiIdempotencyRecord.scope == scope,
                        ApiIdempotencyRecord.idempotency_key == key,
                    )
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return
        rec = ApiIdempotencyRecord(
            ledger_id=int(ledger_id) if ledger_id is not None else None,
            scope=scope,
            idempotency_key=key,
            request_hash=req_hash,
            status_code=int(status_code),
            response_json=json.dumps(response_body, ensure_ascii=False, default=str),
        )
        session.add(rec)
        await session.flush()


class IdempotencyService:
    """数据库级通用写接口幂等防重"""

    @staticmethod
    def check_replay(scope: str, idempotency_key: Optional[str], payload: dict) -> Optional[dict]:
        """检查请求幂等键是否已处理；若命中则直接返回缓存响应防止重复写入。"""
        clean_key = (idempotency_key or "").strip()
        if not clean_key:
            return None
        if len(clean_key) > 128:
            raise ValueError("Idempotency-Key 长度不能超过 128 个字符")
        req_hash = compute_request_hash(payload)
        hit = run_async(_lookup_async(scope, clean_key, req_hash))
        if hit is not None:
            body = dict(hit["body"]) if isinstance(hit["body"], dict) else {"data": hit["body"]}
            body["idempotent_replay"] = True
            return {"status_code": hit["status_code"], "body": body}
        return None

    @staticmethod
    def save_response(
        ledger_id: Optional[int],
        scope: str,
        idempotency_key: Optional[str],
        payload: dict,
        response_body: dict,
        status_code: int = 200,
    ) -> None:
        """将本次写操作响应结果与幂等键落库保存供后续重试安全重放。"""
        clean_key = (idempotency_key or "").strip()
        if not clean_key:
            return
        req_hash = compute_request_hash(payload)
        run_async(_save_async(ledger_id, scope, clean_key, req_hash, status_code, response_body))
