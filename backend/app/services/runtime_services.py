from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.config import settings
from app.core.workspace import resolve_workspace_root
from app.services.context.builder import ContextBuilder
from app.services.context.cleanup import PostCompactCleanupService
from app.services.context.compactions import ContextCompactionStore
from app.services.context.compactor import ContextCompactor
from app.services.context.microcompact import ContextMicroCompactor
from app.services.context.prompt_cache import PromptCacheService
from app.services.context.report import ContextReportService
from app.services.context.restore import PostCompactRestoreService
from app.services.context.rounds import ContextRoundBuilder
from app.services.context.skill_material import SkillMaterialService
from app.services.context.snip import ContextSnipService
from app.services.handoff.generator import HandoffGenerator
from app.services.handoff.injector import HandoffInjector
from app.services.handoff.store import HandoffStore
from app.services.memory.extractor import MemoryExtractor
from app.services.memory.consolidator import MemoryConsolidationService
from app.services.memory.instruction_loader import InstructionMemoryLoader
from app.services.memory.memdir import MemoryDirectoryService
from app.services.memory.memdir_retriever import MemoryDirectoryRetriever
from app.services.memory.model_selector import MemoryModelSelector
from app.services.memory.policy_prompt import MemoryPolicyPromptService
from app.services.memory.session_memory import SessionMemoryService
from app.services.memory.turn_end_extractor import TurnEndMemoryExtractor
from app.services.security.approvals import ApprovalService
from app.services.security.hooks import HookManager
from app.services.security.policy import PolicyEngine
from app.services.security.workspace import WorkspaceGuard
from app.services.subagents import SubagentProfileService


def resolve_agent_workspace_root() -> Path:
    return resolve_workspace_root()


@dataclass(frozen=True)
class RuntimeServices:
    context_builder: ContextBuilder
    context_compactor: ContextCompactor
    context_snip: ContextSnipService
    context_microcompactor: ContextMicroCompactor
    post_compact_restore: PostCompactRestoreService
    post_compact_cleanup: PostCompactCleanupService
    context_report: ContextReportService
    skill_material: SkillMaterialService
    context_round_builder: ContextRoundBuilder
    context_compaction_store: ContextCompactionStore
    prompt_cache: PromptCacheService
    handoff_store: HandoffStore
    handoff_generator: HandoffGenerator
    handoff_injector: HandoffInjector
    instruction_memory_loader: InstructionMemoryLoader
    memory_policy_prompt: MemoryPolicyPromptService
    memory_directory: MemoryDirectoryService
    memory_model_selector: MemoryModelSelector
    memdir_retriever: MemoryDirectoryRetriever
    memory_extractor: MemoryExtractor
    turn_end_memory_extractor: TurnEndMemoryExtractor
    memory_consolidator: MemoryConsolidationService
    session_memory: SessionMemoryService
    policy_engine: PolicyEngine
    approval_service: ApprovalService
    workspace_guard: WorkspaceGuard
    hook_manager: HookManager
    subagent_profiles: SubagentProfileService


def create_runtime_services() -> RuntimeServices:
    context_compactor = ContextCompactor()
    context_snip = ContextSnipService(
        min_rounds=settings.context_snip_min_rounds,
        preserve_recent_rounds=settings.context_snip_preserve_recent_rounds,
        max_rounds=settings.context_snip_max_rounds,
    )
    context_microcompactor = ContextMicroCompactor(
        preserve_recent_tool_results=settings.context_microcompact_preserve_recent_tool_results,
    )
    post_compact_restore = PostCompactRestoreService()
    post_compact_cleanup = PostCompactCleanupService()
    skill_material = SkillMaterialService()
    context_report = ContextReportService()
    context_round_builder = ContextRoundBuilder()
    context_compaction_store = ContextCompactionStore()
    prompt_cache = PromptCacheService()
    handoff_store = HandoffStore()
    memory_directory = MemoryDirectoryService(memory_dir=settings.memory_dir)
    memory_model_selector = MemoryModelSelector()
    workspace_guard = WorkspaceGuard(resolve_agent_workspace_root())
    return RuntimeServices(
        context_builder=ContextBuilder(
            compactor=context_compactor,
            compaction_store=context_compaction_store,
            snip_service=context_snip,
            microcompactor=context_microcompactor,
        ),
        context_compactor=context_compactor,
        context_snip=context_snip,
        context_microcompactor=context_microcompactor,
        post_compact_restore=post_compact_restore,
        post_compact_cleanup=post_compact_cleanup,
        context_report=context_report,
        skill_material=skill_material,
        context_round_builder=context_round_builder,
        context_compaction_store=context_compaction_store,
        prompt_cache=prompt_cache,
        handoff_store=handoff_store,
        handoff_generator=HandoffGenerator(store=handoff_store),
        handoff_injector=HandoffInjector(store=handoff_store),
        instruction_memory_loader=InstructionMemoryLoader(),
        memory_policy_prompt=MemoryPolicyPromptService(),
        memory_directory=memory_directory,
        memory_model_selector=memory_model_selector,
        memdir_retriever=MemoryDirectoryRetriever(
            memory_directory=memory_directory,
            model_selector=memory_model_selector,
        ),
        memory_extractor=MemoryExtractor(
            memory_directory=memory_directory,
        ),
        turn_end_memory_extractor=TurnEndMemoryExtractor(
            memory_directory=memory_directory,
        ),
        memory_consolidator=MemoryConsolidationService(
            memory_directory=memory_directory,
        ),
        session_memory=SessionMemoryService(),
        policy_engine=PolicyEngine(workspace_guard=workspace_guard),
        approval_service=ApprovalService(),
        workspace_guard=workspace_guard,
        hook_manager=HookManager(),
        subagent_profiles=SubagentProfileService(),
    )


runtime_services = create_runtime_services()
