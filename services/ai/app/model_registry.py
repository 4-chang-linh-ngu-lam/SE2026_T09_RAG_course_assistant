from app.common.db import Base
from app.modules.indexing.models import (
    DocumentIndexingRun,
    IndexedDocumentVersion,
    RetrievalGeneration,
)
from app.modules.quiz.models import QuizItemDraft, QuizJob, QuizUnitFactCache
from app.modules.tutor.models import Conversation, FigureReading, Message, TutorConfigRow
from app.runtime.models import GenerationProvenance

__all__ = [
    "Conversation",
    "DocumentIndexingRun",
    "FigureReading",
    "GenerationProvenance",
    "IndexedDocumentVersion",
    "Message",
    "QuizItemDraft",
    "QuizJob",
    "QuizUnitFactCache",
    "RetrievalGeneration",
    "TutorConfigRow",
    "load_metadata",
]


def load_metadata():
    return Base.metadata
