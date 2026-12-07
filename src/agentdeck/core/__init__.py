"""Core AgentDeck modules."""

from .agentdeck import AgentDeck
from .configuration import ConfigurationDiagnostic, ConfigurationError
from .assembly import (
    Assembly,
    AssemblyRun,
    PlayerFactory,
    PreparedAssembly,
    PreparationReport,
    AssemblyPreparationError,
    validate_assembly,
    execute_prepared_assembly,
    inspect_provider_call_custody,
    prepare_assembly,
)
from .console import Console
from .event_bus import EventBus
from .match_runtime import MatchRuntime
from .mechanics import SimultaneousGame, SimultaneousLoop, TurnResult
from .provider_call_journal import (
    FilesystemProviderCallJournal,
    MemoryProviderCallJournal,
    ProviderCallCustodyError,
    ProviderCallJournal,
)
from .recorder import Recorder
from .replay import ReplayEngine
from .session import AgentDeckConfig, SessionContext

__all__ = [
    "AgentDeck",
    "Assembly",
    "AssemblyRun",
    "PlayerFactory",
    "ConfigurationDiagnostic",
    "ConfigurationError",
    "PreparedAssembly",
    "PreparationReport",
    "AssemblyPreparationError",
    "validate_assembly",
    "prepare_assembly",
    "execute_prepared_assembly",
    "inspect_provider_call_custody",
    "Console",
    "EventBus",
    "MatchRuntime",
    "SimultaneousGame",
    "SimultaneousLoop",
    "TurnResult",
    "FilesystemProviderCallJournal",
    "MemoryProviderCallJournal",
    "ProviderCallCustodyError",
    "ProviderCallJournal",
    "Recorder",
    "ReplayEngine",
    "AgentDeckConfig",
    "SessionContext",
]
