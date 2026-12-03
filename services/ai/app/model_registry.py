from app.common.db import Base
from app.modules.indexing.ingestion_models import IngestionJob
from app.modules.indexing.models import IndexedDocumentVersion
from app.modules.indexing.recovery_models import IndexRecoveryJob
from app.modules.learning_jobs.models import LearningAIJob
from app.modules.quiz.models import QuizItemDraft, QuizJob
from app.modules.tutor.models import Conversation, Message, TutorConfigRow
from app.runtime.models import (
    ExternalAIBudgetReservation,
    ExternalAIBudgetState,
    GenerationProvenance,
)

__all__ = [
    "Conversation",
    "ExternalAIBudgetReservation",
    "ExternalAIBudgetState",
    "GenerationProvenance",
    "IndexRecoveryJob",
    "IndexedDocumentVersion",
    "IngestionJob",
    "LearningAIJob",
    "Message",
    "QuizItemDraft",
    "QuizJob",
    "TutorConfigRow",
    "load_metadata",
]


def load_metadata():
    return Base.metadata
