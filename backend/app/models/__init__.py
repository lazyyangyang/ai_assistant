from app.models.base import Base
from app.models.user import User
from app.models.resume import Resume
from app.models.chat import ChatSession, ChatMessage
from app.models.auth_session import AuthSession
from app.models.chat_run import ChatRun
from app.models import attachment  # Register attachment tables in Base.metadata.
from app.models import interview  # Register immutable preparation snapshots.
from app.models import interview_index

__all__ = ["Base", "User", "Resume", "ChatSession", "ChatMessage", "AuthSession"]
