from abc import ABC, abstractmethod
from datetime import UTC, datetime

from velofetch.domain.entities.media import ContactSubmission
from velofetch.domain.repo.interfaces import ContactRepository


class SubmitContactUseCase(ABC):
    @abstractmethod
    async def execute(self, name: str, email: str, message: str) -> str:
        """Record a contact submission with a UTC GDPR consent timestamp."""


class SubmitContactUseCaseImpl(SubmitContactUseCase):
    def __init__(self, contact_repo: ContactRepository) -> None:
        self._contact_repo = contact_repo

    async def execute(self, name: str, email: str, message: str) -> str:
        submission = ContactSubmission(
            name=name.strip(),
            email=email.strip().lower(),
            message=message.strip(),
            consent_timestamp=datetime.now(UTC),
        )
        return await self._contact_repo.save_submission(submission)
