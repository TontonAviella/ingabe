"""What a route that spends AI credit depends on: the person may ask Sage, as src/services/allowances.py decides.

Put it in the route's `dependencies=[...]`: they run before the rest, so a refused request makes and starts nothing."""

from fastapi import Depends, HTTPException, status

from src.dependencies.session import UserContext, verify_session_required
from src.services import allowances


async def question_left(session: UserContext = Depends(verify_session_required)) -> None:
    """429, in plain words, when the person asked Sage as much as they may today."""
    try:
        await allowances.check_question(session.get_user_id())
    except allowances.Used as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e)) from e


async def sage_on(session: UserContext = Depends(verify_session_required)) -> None:
    """403, in plain words, when the owner of Ingabe switched Sage off for this person."""
    try:
        await allowances.check_switched_on(session.get_user_id())
    except allowances.Used as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e
