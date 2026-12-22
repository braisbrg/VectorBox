"""Centralised `onboarding_completed` and real-rating counter maintenance."""
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import User, UserRating

# Same threshold used by the carousel `/rate` endpoint (routers/onboarding.py:517).
# Centralising it here so any future tuning is one-line change.
ONBOARDING_THRESHOLD = 15


def real_onboarding_rating_clause():
    """Count only explicit ratings or likes (excludes watchlist-only and rejections)."""
    return or_(UserRating.rating.isnot(None), UserRating.is_liked.is_(True))


async def count_real_onboarding_ratings(db: AsyncSession, user_id: int) -> int:
    """Count rated or liked UserRating rows for `user_id`."""
    return (await db.scalar(select(func.count(UserRating.id)).where(UserRating.user_id == user_id, real_onboarding_rating_clause()))) or 0


async def maybe_complete_onboarding(user_id: int, db: AsyncSession, *, threshold: int = ONBOARDING_THRESHOLD, commit: bool = True) -> bool:
    """Refresh onboarding count and flip `onboarding_completed` once threshold is reached."""
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None or user.onboarding_completed:
        return False

    count = await count_real_onboarding_ratings(db, user_id)

    user.onboarding_ratings_count = count
    flipped = False
    if count >= threshold:
        user.onboarding_completed = True
        flipped = True

    if commit:
        await db.commit()

    return flipped
