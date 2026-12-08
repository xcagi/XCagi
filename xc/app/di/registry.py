"""
Process-wide service registry (composition root).

Replaces scattered ``global _foo_service`` singletons with one replaceable container.
Tests: ``set_service_registry(CustomServiceContainer(...))`` or ``reset_service_registry()``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, cast

if TYPE_CHECKING:
    from app.application.agent_orchestrator.run_models import AgentRun
    from app.application.agent_orchestrator.run_repository import AgentRunRepository
    from app.application.ai_chat_app_service import AIChatApplicationService
    from app.application.customer_app_service import CustomerApplicationService
    from app.application.facades.shipment_event_primary import (
        ShipmentApplicationServiceEventPrimary,
    )
    from app.application.file_analysis_app_service import FileAnalysisService
    from app.application.shipment_app_service import ShipmentApplicationService
    from app.application.template_app_service import TemplateApplicationService
    from app.application.unit_products_import_app_service import UnitProductsImportService
    from app.application.workflow.ports import WorkflowRuntime
    from app.application.workflow.workflow_types import PlanGraph
    from app.domain.shared_services.auth_service import AuthService
    from app.domain.shared_services.extract_log_service import ExtractLogService
    from app.domain.shared_services.materials_service import MaterialsService
    from app.domain.shared_services.product_import_service import ProductImportService
    from app.domain.shared_services.products_service import ProductsService
    from app.domain.shared_services.session_service import SessionService
    from app.domain.shared_services.user_preference_service import UserPreferenceService
    from app.domain.shared_services.user_service import UserService
    from app.infrastructure.persistence.contract_expiry_notification_repository import (
        ContractExpiryNotificationRepository,
    )
    from app.infrastructure.session.session_manager import SessionManager

_lock = threading.RLock()
_registry: Optional[ServiceContainer] = None


class ServiceContainer:
    """Lazily constructed application and infrastructure services (single process)."""

    __slots__ = (
        "_session_service",
        "_auth_service",
        "_user_service",
        "_user_preference_service",
        "_customer_application_service",
        "_ai_chat_application_service",
        "_unit_products_import_application_service",
        "_file_analysis_application_service",
        "_template_application_service",
        "_materials_service",
        "_products_service",
        "_extract_log_service",
        "_product_import_service",
        "_shipment_application_service_core",
        "_shipment_event_primary_facade",
    )

    def __init__(self) -> None:
        self._session_service = None
        self._auth_service = None
        self._user_service = None
        self._user_preference_service = None
        self._customer_application_service = None
        self._ai_chat_application_service = None
        self._unit_products_import_application_service = None
        self._file_analysis_application_service = None
        self._template_application_service: TemplateApplicationService | None = None
        self._materials_service = None
        self._products_service = None
        self._extract_log_service = None
        self._product_import_service = None
        self._shipment_application_service_core = None
        self._shipment_event_primary_facade = None

    def _lazy(self, attr: str, factory):
        """线程安全懒加载：模块级 ``_lock``（RLock，可重入）下双重检查初始化。

        避免多个请求并发首次访问同一懒加载属性时各自构造一个实例。
        """
        if getattr(self, attr) is None:
            with _lock:
                if getattr(self, attr) is None:
                    setattr(self, attr, factory())
        return getattr(self, attr)

    # --- core HTTP / session services ---

    @property
    def session_manager(self) -> SessionManager:
        from app.infrastructure.session.session_manager import get_session_manager

        return get_session_manager()

    @property
    def contract_expiry_notifications(self) -> ContractExpiryNotificationRepository:
        from app.infrastructure.persistence.contract_expiry_notification_repository import (
            get_contract_expiry_notification_repository,
        )

        return get_contract_expiry_notification_repository()

    @property
    def session_service(self) -> SessionService:
        from app.domain.shared_services.session_service import SessionService

        return cast("SessionService", self._lazy("_session_service", SessionService))

    @property
    def auth_service(self) -> AuthService:
        from app.domain.shared_services.auth_service import AuthService

        return cast("AuthService", self._lazy("_auth_service", AuthService))

    @property
    def user_service(self) -> UserService:
        from app.domain.shared_services.user_service import UserService

        return cast("UserService", self._lazy("_user_service", UserService))

    @property
    def user_preference_service(self) -> UserPreferenceService:
        from app.domain.shared_services.user_preference_service import UserPreferenceService

        return cast(
            "UserPreferenceService", self._lazy("_user_preference_service", UserPreferenceService)
        )

    # --- application services (formerly module-level singletons) ---

    def execute_relay_git_operation(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        from app.infrastructure.relay.gitops import handle_git_op

        return handle_git_op(kind, payload)

    def list_payment_orders(self, *, require_complete: bool = False, require_source: bool = False) -> list[dict[str, Any]]:
        """Read the configured order source for this reconciliation pass."""
        from app.infrastructure.payment.order_store import list_orders
        from app.infrastructure.payment.payment_sot import model_payment_backend

        if require_source and model_payment_backend() != "json":
            raise ValueError("local payment order source unavailable")
        return list_orders(require_complete=require_complete, require_source=require_source)

    def resolve_purchase_unit_name(self, supplied_name: str) -> str | None:
        """Resolve against the active tenant on each call."""
        from app.infrastructure.lookups.purchase_unit_resolver import resolve_purchase_unit

        unit = resolve_purchase_unit(supplied_name)
        return unit.unit_name if unit is not None else None

    @property
    def customer_application_service(self) -> CustomerApplicationService:
        from app.application.customer_app_service import CustomerApplicationService

        return cast(
            "CustomerApplicationService",
            self._lazy("_customer_application_service", CustomerApplicationService),
        )

    def invalidate_customer_application_service(self) -> None:
        self._customer_application_service = None

    @property
    def ai_chat_application_service(self) -> AIChatApplicationService:
        def _factory() -> AIChatApplicationService:
            from app.application.ai_chat_app_service import AIChatApplicationService

            # Business execution is owned by AgentOrchestrator's durable LangGraph run.
            return AIChatApplicationService()

        return cast(
            "AIChatApplicationService",
            self._lazy("_ai_chat_application_service", _factory),
        )

    @property
    def unit_products_import_application_service(self) -> UnitProductsImportService:
        from app.application.unit_products_import_app_service import UnitProductsImportService

        return cast(
            "UnitProductsImportService",
            self._lazy(
                "_unit_products_import_application_service",
                UnitProductsImportService,
            ),
        )

    @property
    def file_analysis_application_service(self) -> FileAnalysisService:
        from app.application.file_analysis_app_service import FileAnalysisService

        return cast(
            "FileAnalysisService",
            self._lazy("_file_analysis_application_service", FileAnalysisService),
        )

    @property
    def template_application_service(self) -> TemplateApplicationService:
        def _factory() -> TemplateApplicationService:
            from app.application.template_app_service import TemplateApplicationService
            from app.infrastructure.templates.template_store_impl import FileSystemTemplateStore

            base_dir = str(Path(__file__).resolve().parents[2])
            return TemplateApplicationService(FileSystemTemplateStore(base_dir=base_dir))

        return cast(
            "TemplateApplicationService",
            self._lazy("_template_application_service", _factory),
        )

    def set_template_application_service(self, service: TemplateApplicationService | None) -> None:
        self._template_application_service = service

    @property
    def materials_service(self) -> MaterialsService:
        def _factory() -> MaterialsService:
            from app.domain.shared_services.materials_service import MaterialsService
            from app.infrastructure.repositories.material_repository_impl import (
                SQLAlchemyMaterialRepository,
            )

            return MaterialsService(SQLAlchemyMaterialRepository())

        return cast("MaterialsService", self._lazy("_materials_service", _factory))

    @property
    def products_service(self) -> ProductsService:
        def _factory() -> ProductsService:
            from app.domain.shared_services.products_service import ProductsService
            from app.mod_sdk.erp_repository_registry import resolve_products_repository

            repo, _provider = resolve_products_repository()
            return ProductsService(repo)

        return cast("ProductsService", self._lazy("_products_service", _factory))

    @property
    def extract_log_service(self) -> ExtractLogService:
        from app.domain.shared_services.extract_log_service import ExtractLogService

        return cast("ExtractLogService", self._lazy("_extract_log_service", ExtractLogService))

    @property
    def product_import_service(self) -> ProductImportService:
        from app.domain.shared_services.product_import_service import ProductImportService
        from app.infrastructure.mods.hooks import trigger

        return cast(
            "ProductImportService",
            self._lazy(
                "_product_import_service", lambda: ProductImportService(hook_trigger=trigger)
            ),
        )

    @property
    def shipment_application_service_core(self) -> ShipmentApplicationService:
        def _factory() -> ShipmentApplicationService:
            from app.application.shipment_app_service import ShipmentApplicationService
            from app.infrastructure.documents.shipment_document_generator_impl import (
                LegacyShipmentDocumentGenerator,
            )
            from app.infrastructure.persistence.purchase_unit_query_impl import (
                SQLAlchemyPurchaseUnitQuery,
            )
            from app.infrastructure.persistence.shipment_record_command_impl import (
                SQLAlchemyShipmentRecordCommand,
            )
            from app.infrastructure.persistence.shipment_record_query_impl import (
                SQLAlchemyShipmentRecordQuery,
            )
            from app.infrastructure.persistence.shipment_record_store_impl import (
                SQLAlchemyShipmentRecordStore,
            )
            from app.mod_sdk.erp_repository_registry import resolve_shipment_repository

            shipment_repo, _provider = resolve_shipment_repository()
            return ShipmentApplicationService(
                repository=shipment_repo,
                document_generator=LegacyShipmentDocumentGenerator(),
                record_store=SQLAlchemyShipmentRecordStore(),
                record_query=SQLAlchemyShipmentRecordQuery(),
                record_command=SQLAlchemyShipmentRecordCommand(),
                purchase_unit_query=SQLAlchemyPurchaseUnitQuery(),
            )

        return cast(
            "ShipmentApplicationService", self._lazy("_shipment_application_service_core", _factory)
        )

    @property
    def shipment_event_primary_facade(self) -> ShipmentApplicationServiceEventPrimary:
        def _factory() -> ShipmentApplicationServiceEventPrimary:
            from app.application.facades.shipment_event_primary import (
                ShipmentApplicationServiceEventPrimary,
            )

            return ShipmentApplicationServiceEventPrimary(self.shipment_application_service_core)

        return cast(
            "ShipmentApplicationServiceEventPrimary",
            self._lazy("_shipment_event_primary_facade", _factory),
        )

    def invalidate_shipment_wiring(self) -> None:
        """Clear shipment singletons (tests / hot-reload hooks)."""
        self._shipment_application_service_core = None
        self._shipment_event_primary_facade = None

    @contextmanager
    def workflow_runtime(
        self,
        *,
        repository: AgentRunRepository,
        run: AgentRun,
        plan: PlanGraph,
        parallel: bool,
        dispatch: Callable[..., dict[str, Any]],
    ) -> Iterator[tuple[WorkflowRuntime, str]]:
        """Bind the existing graph to its original repository and checkpoint lifetime."""
        from app.infrastructure.workflow.checkpoint_bridge import (
            open_run_checkpointer,
            run_checkpoint_thread,
        )
        from app.infrastructure.workflow.langgraph_runtime import XCAGILangGraphRuntime

        with open_run_checkpointer(repository) as saver:
            thread_id = run_checkpoint_thread(run, plan, parallel=parallel) if saver else ""
            yield (
                XCAGILangGraphRuntime(
                    tool_dispatcher=dispatch, native_checkpointer=saver, thread_id=thread_id
                ),
                thread_id,
            )

    def summary_runtime(self) -> Any:
        from app.infrastructure.workflow.langgraph_runtime import summary_runtime

        return summary_runtime()


def get_service_registry() -> ServiceContainer:
    global _registry
    with _lock:
        if _registry is None:
            _registry = ServiceContainer()
        return _registry


def set_service_registry(container: Optional[ServiceContainer]) -> None:
    """Replace the entire registry (tests). Pass ``None`` to drop the current container.

    Durable AgentRun records stay in their repository when the process-local
    application container is replaced.
    """
    global _registry
    with _lock:
        _registry = container


def reset_service_registry() -> None:
    """Drop the registry so the next ``get_service_registry()`` builds a fresh container."""
    set_service_registry(None)
