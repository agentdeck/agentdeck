"""AgentDeck - Open execution and Research system for AI agents in game scenarios."""

__version__ = "0.5.0"

# Controller implementations
from .controllers import ActionOnlyController, ReasoningController

# Core imports
from .core.agentdeck import AgentDeck
from .core.console import BatchStoppedError
from .core.configuration import ConfigurationDiagnostic, ConfigurationError
from .core.checkpoint import CheckpointError
from .core.assembly import (
    Assembly,
    AssemblyArtifact,
    AssemblyExecution,
    AssemblyExecutionError,
    AssemblyRecordReceipt,
    AssemblyRun,
    AssemblyRunExecution,
    PlayerFactory,
    PreparedAssembly,
    PreparationReport,
    AssemblyPreparationError,
    validate_assembly,
    execute_prepared_assembly,
    inspect_provider_call_custody,
    prepare_assembly,
)

# Base classes for extension
from .core.base import Controller, Game, Player, Renderer, Spectator
from .core.match_runtime import MatchRuntime
from .core.mechanics import SimultaneousGame, SimultaneousLoop, TurnBasedGame, TurnResult

# Prompt composition
from .core.prompt_builder import PromptBuilder
from .core.provider_call_journal import (
    FilesystemProviderCallJournal,
    MemoryProviderCallJournal,
    ProviderCallCustodyError,
    ProviderCallJournal,
)

# Recorder and Replay
from .core.recorder import Recorder
from .core.replay import ReplayEngine
from .core.session import AgentDeckConfig, ConclusionPolicy, SessionConfig, SessionContext
from .core.teams import Team
from .core.types import (
    ActionResult,
    Event,
    GameStatus,
    HandshakeContext,
    HandshakeResponse,
    HandshakeResult,
    LifecyclePhase,
    LogLevel,
    MatchContext,
    MatchResult,
    MatchResults,
    PlayerResponseUnavailableError,
    ProviderResponseProjectionError,
    PromptBlock,
    PromptBundle,
    PromptContext,
    RenderResult,
    TemplateError,
    TurnContext,
)

# Game examples
from .games.examples.battle import BattleGame
from .games.examples.archivist_choice import ArchivistChoiceGame
from .games.examples.fixed_damage import FixedDamageGame
from .games.examples.hangman import HangmanGame
from .games.examples.variable_damage import VariableDamageGame

# Player implementations
from .players import ClaudePlayer, GeminiPlayer, GPTPlayer, HumanPlayer, MockPlayer, OllamaPlayer

# Research contracts
from .research import (
    BlockedStudyRun,
    ConditionAssignment,
    ConditionTarget,
    CorpusRecord,
    Evidence,
    EvidenceCitation,
    EvidenceDiagnostic,
    Finding,
    FindingAuthor,
    FindingDeclaration,
    GameResearchProfile,
    Hypothesis,
    MeasureArtifact,
    MeasureDeclaration,
    MeasureDiagnostic,
    MeasureInput,
    MeasureOutput,
    MeasureReference,
    MeasureResult,
    PreparedGameResearchProfile,
    PreparedMeasure,
    PreparedExecutionGroup,
    PreparedStudy,
    RecordCorpus,
    ResearchOperationalization,
    ResearchOpportunity,
    SourceLocator,
    StudyCell,
    StudyAnalysis,
    StudyCondition,
    StudyContinuation,
    StudyDefinition,
    StudyDiagnostic,
    StudyExecutionGroup,
    StudyExecution,
    StudyExecutionError,
    StudyGroupExecution,
    StudyLineage,
    StudyPhase,
    StudyRecordReceipt,
    StudyRunExecution,
    StudySelection,
    StudyValidationError,
    load_study,
    execute_prepared_study,
    continue_prepared_study,
    plan_study_continuation,
    recover_study_execution,
    validate_study_execution_chain,
    load_study_execution,
    analyze_study,
    build_record_corpus,
    derive_evidence,
    evaluate_measure,
    load_finding,
    load_evidence,
    load_game_research_profile,
    load_measure,
    prepare_study,
    prepare_finding,
    prepare_game_research_profile,
    prepare_measure,
    render_finding_markdown,
    write_finding_report,
    select_study,
)

# Renderer implementations
from .renderers import TextRenderer

# Spectator implementations
from .spectators import (
    MatchReporter,
    ProgressDisplay,
    StatsTracker,
    TokenUsageTracker,
)

__all__ = [
    # Main
    "AgentDeck",
    "BatchStoppedError",
    "CheckpointError",
    "BlockedStudyRun",
    "Assembly",
    "AssemblyRun",
    "AssemblyArtifact",
    "AssemblyExecution",
    "AssemblyExecutionError",
    "AssemblyRecordReceipt",
    "PlayerFactory",
    "AssemblyRunExecution",
    "ConfigurationDiagnostic",
    "ConfigurationError",
    "PreparedAssembly",
    "PreparationReport",
    "AssemblyPreparationError",
    "validate_assembly",
    "prepare_assembly",
    "execute_prepared_assembly",
    "inspect_provider_call_custody",
    "AgentDeckConfig",
    "ConclusionPolicy",
    "SessionContext",
    "SessionConfig",
    "ProviderCallJournal",
    "MemoryProviderCallJournal",
    "FilesystemProviderCallJournal",
    "ProviderCallCustodyError",
    # Base classes
    "Game",
    "Player",
    "Renderer",
    "Controller",
    "Spectator",
    "TurnBasedGame",
    "SimultaneousGame",
    "SimultaneousLoop",
    "TurnResult",
    "MatchRuntime",
    # Types
    "ActionResult",
    "GameStatus",
    "Team",
    "Event",
    "MatchResult",
    "MatchResults",
    "PlayerResponseUnavailableError",
    "ProviderResponseProjectionError",
    "LogLevel",
    "LifecyclePhase",
    "PromptBundle",
    "PromptBlock",
    "PromptContext",
    "RenderResult",
    "TemplateError",
    "HandshakeContext",
    "HandshakeResponse",
    "HandshakeResult",
    "MatchContext",
    "TurnContext",
    # LLM Players
    "GPTPlayer",
    "ClaudePlayer",
    "GeminiPlayer",
    "OllamaPlayer",
    # Human-controlled Players
    "HumanPlayer",
    # Testing
    "MockPlayer",
    # Renderers
    "TextRenderer",
    # Controllers
    "ActionOnlyController",
    "ReasoningController",
    # Research
    "ConditionAssignment",
    "ConditionTarget",
    "CorpusRecord",
    "Evidence",
    "EvidenceCitation",
    "EvidenceDiagnostic",
    "Finding",
    "FindingAuthor",
    "FindingDeclaration",
    "GameResearchProfile",
    "Hypothesis",
    "MeasureArtifact",
    "MeasureDeclaration",
    "MeasureDiagnostic",
    "MeasureInput",
    "MeasureOutput",
    "MeasureReference",
    "MeasureResult",
    "PreparedGameResearchProfile",
    "PreparedMeasure",
    "PreparedExecutionGroup",
    "PreparedStudy",
    "RecordCorpus",
    "ResearchOperationalization",
    "ResearchOpportunity",
    "SourceLocator",
    "StudyCell",
    "StudyAnalysis",
    "StudyCondition",
    "StudyContinuation",
    "StudyDefinition",
    "StudyDiagnostic",
    "StudyExecutionGroup",
    "StudyExecution",
    "StudyExecutionError",
    "StudyGroupExecution",
    "StudyLineage",
    "StudyPhase",
    "StudyRecordReceipt",
    "StudyRunExecution",
    "StudySelection",
    "StudyValidationError",
    "load_study",
    "prepare_study",
    "select_study",
    "execute_prepared_study",
    "continue_prepared_study",
    "plan_study_continuation",
    "recover_study_execution",
    "validate_study_execution_chain",
    "load_study_execution",
    "analyze_study",
    "build_record_corpus",
    "derive_evidence",
    "evaluate_measure",
    "load_finding",
    "load_evidence",
    "load_game_research_profile",
    "load_measure",
    "prepare_finding",
    "prepare_game_research_profile",
    "prepare_measure",
    "render_finding_markdown",
    "write_finding_report",
    # Spectators
    "StatsTracker",
    "ProgressDisplay",
    "TokenUsageTracker",
    "MatchReporter",
    # Games
    "ArchivistChoiceGame",
    "BattleGame",
    "FixedDamageGame",
    "HangmanGame",
    "VariableDamageGame",
    # Prompt composition
    "PromptBuilder",
    # Recording
    "Recorder",
    "ReplayEngine",
    # Version
    "__version__",
]

# Native structured decisions and opt-in finite response contracts.
from .players import TypeSafePlayer
from .controllers import TypeSafeChoiceController
from .core.interaction import (
    Choice,
    ResponseContract,
    ResolvedInteraction,
    InteractionContractError,
)
from .core.mechanics.choice_game import ChoiceGame
from .core.preflight import preflight_assembly
from .core.types import ParseResult, ProviderRequestError

__all__ += [
    "TypeSafePlayer",
    "TypeSafeChoiceController",
    "Choice",
    "ResponseContract",
    "ResolvedInteraction",
    "InteractionContractError",
    "ChoiceGame",
    "preflight_assembly",
    "ParseResult",
    "ProviderRequestError",
]
