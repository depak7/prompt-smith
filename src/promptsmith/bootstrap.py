"""Composition root: the one place that picks concrete adapters from Settings."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from promptsmith.adapters.llm.openai_compat import OpenAICompatLLM
from promptsmith.adapters.store.postgres import PostgresStore
from promptsmith.adapters.recorders.log import LogRecorder
from promptsmith.adapters.signals.http_headers import HeaderSignals
from promptsmith.config import Settings
from promptsmith.core.agents import agent_from_flag
from promptsmith.core.evaluation import CallEvaluator
from promptsmith.core.experiments import NoExperiments
from promptsmith.core.governance import Governor
from promptsmith.core.judge import LLMJudge
from promptsmith.core.models import CallContext, FlagResult, PromptVariant
from promptsmith.core.pinning import PinningResolver
from promptsmith.core.pipeline import ChatPipeline
from promptsmith.core.ports import CallSignals, ExperimentSink, FlagEvaluator, LLMClient, TurnRecorder
from promptsmith.core.registry import PromptRegistry
from promptsmith.core.resolver import VariantResolver


class NoFlags:
    """flag_provider=none: always serve the fallback variant."""

    def evaluate(self, flag_key: str, context: CallContext, default: Mapping[str, Any]) -> FlagResult:
        return FlagResult(value=default, error="no flag provider configured")

    def ready(self) -> bool:
        return False

    def refresh(self) -> None:
        pass

    def close(self) -> None:
        pass


@dataclass
class Container:
    settings: Settings
    evaluator: FlagEvaluator
    llm: LLMClient
    signals: CallSignals
    pipeline: ChatPipeline
    registry: PromptRegistry | None = None  # None when control_plane=none
    store: PostgresStore | None = None  # None without database_url
    call_evaluator: CallEvaluator | None = None
    judge_llm: LLMClient | None = None
    governor: Governor | None = None  # needs both store and registry
    experiments: ExperimentSink | None = None  # None unless PROMPTSMITH_EXPERIMENTS=true

    async def start(self) -> None:
        if self.store:
            await self.store.start(self.settings.call_idle_timeout_s)
        if self.call_evaluator:
            self.call_evaluator.start()
        if self.governor:
            self.governor.start()

    async def aclose(self) -> None:
        if self.governor:
            self.governor.stop_loop()
        if self.call_evaluator:
            self.call_evaluator.stop()
        if self.store:
            await self.store.aclose()
        if self.judge_llm:
            await self.judge_llm.aclose()
        await self.llm.aclose()
        self.evaluator.close()
        if self.experiments:
            self.experiments.close()
        if self.registry:
            await self.registry.control_plane.aclose()


def build_evaluator(settings: Settings) -> FlagEvaluator:
    if settings.flag_provider == "none":
        return NoFlags()
    if not settings.flagsmith_environment_key:
        raise ValueError("PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY is required when flag_provider=flagsmith")
    from promptsmith.adapters.flags.flagsmith import flagsmith_evaluator  # optional extra

    return flagsmith_evaluator(
        environment_key=settings.flagsmith_environment_key,
        api_url=settings.flagsmith_api_url,
        # Any agent's flag that is missing from Flagsmith serves the safe fallback prompt.
        fallback_for=lambda name: settings.fallback_variant if agent_from_flag(name) else None,
    )


def build_registry(settings: Settings) -> PromptRegistry | None:
    if settings.control_plane == "none":
        return None
    required = ("admin_api_key", "flagsmith_admin_api_key", "flagsmith_project_id", "flagsmith_environment_client_key")
    if missing := [f"PROMPTSMITH_{name.upper()}" for name in required if not getattr(settings, name)]:
        raise ValueError(f"control_plane=flagsmith needs: {', '.join(missing)}")
    from promptsmith.adapters.control_plane.flagsmith import FlagsmithControlPlane

    control_plane = FlagsmithControlPlane(
        api_url=settings.flagsmith_api_url,
        admin_api_key=settings.flagsmith_admin_api_key,
        project_id=settings.flagsmith_project_id,
        environment_key=settings.flagsmith_environment_client_key,
    )
    return PromptRegistry(control_plane)


def build_experiments(settings: Settings) -> ExperimentSink:
    if not settings.experiments:
        return NoExperiments()
    if settings.flag_provider != "flagsmith" or not settings.flagsmith_environment_key:
        raise ValueError("PROMPTSMITH_EXPERIMENTS=true needs flag_provider=flagsmith and PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY")
    from promptsmith.adapters.experiments.flagsmith import FlagsmithExperiments  # optional extra

    # Self-hosted ("Flagsmith database" warehouse): SDKs send events to the API URL ending in /api/.
    events_url = settings.flagsmith_events_url or settings.flagsmith_api_url.rstrip("/").removesuffix("/v1") + "/"
    return FlagsmithExperiments(
        environment_key=settings.flagsmith_environment_key, api_url=settings.flagsmith_api_url, events_url=events_url
    )


def build_container(
    settings: Settings,
    *,
    evaluator: FlagEvaluator | None = None,
    llm: LLMClient | None = None,
    recorder: TurnRecorder | None = None,
    registry: PromptRegistry | None = None,
    store: PostgresStore | None = None,
    experiments: ExperimentSink | None = None,
) -> Container:
    evaluator = evaluator or build_evaluator(settings)
    experiments = experiments or build_experiments(settings)
    llm = llm or OpenAICompatLLM(settings.upstream_base_url, settings.upstream_api_key)
    if store is None and settings.database_url:
        store = PostgresStore(settings.database_url)
    resolver = PinningResolver(
        VariantResolver(evaluator, PromptVariant.from_payload(settings.fallback_variant)), store, experiments=experiments
    )
    pipeline = ChatPipeline(resolver, llm, recorder or store or LogRecorder())

    judge_llm, call_evaluator = None, None
    if store is not None:
        judge = None
        if settings.judge_model:
            judge_llm = OpenAICompatLLM(
                settings.judge_base_url or settings.upstream_base_url, settings.judge_api_key or settings.upstream_api_key
            )
            judge = LLMJudge(judge_llm, settings.judge_model)
        call_evaluator = CallEvaluator(store, judge, workers=settings.eval_workers, experiments=experiments)

    registry = registry or build_registry(settings)
    governor = None
    if store is not None and registry is not None:
        governor = Governor(store, registry.control_plane, refresh=evaluator.refresh, tick_s=settings.governor_tick_s)

    return Container(
        settings, evaluator, llm, HeaderSignals(), pipeline, registry, store, call_evaluator, judge_llm, governor,
        experiments if settings.experiments else None,
    )
