"""Tenant-scoped CRM commands on the caller's host database transaction."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import or_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.application.sales_lifecycle_service import (
    STATE_CONFIRMED,
    SalesLifecycleError,
    SalesLifecycleService,
)
from app.application.sales_app_service import SalesAppService
from app.application.customer_creation_receipt import record_customer_creation
from app.db.models import (
    CrmContact,
    CrmFollowup,
    CrmLead,
    CrmOpportunity,
    CrmQuoteVersion,
    PurchaseUnit,
    SalesOrder,
)
from app.db.tenant_filter import tenant_filter_installed
from app.domain.task_lifecycle.control import SessionBook, TaskLifecycleError
from app.infrastructure.tenant_scope import current_tenant_id, owned_tenant_id

from .inputs import CrmError, amount_field, digest, due_date, quote_fields, record_id, text_field

__all__ = ["CrmCore", "CrmError"]

_MODELS = {
    "leads": CrmLead,
    "customers": PurchaseUnit,
    "contacts": CrmContact,
    "opportunities": CrmOpportunity,
    "followups": CrmFollowup,
}
_SEARCH = {
    CrmLead: ("name", "company", "contact_name", "phone"),
    PurchaseUnit: ("unit_name", "contact_person", "contact_phone"),
    CrmContact: ("name", "phone", "email", "title"),
    CrmOpportunity: ("name",),
    CrmFollowup: ("content", "next_action"),
}
_OPEN_STAGES = ("new", "qualified", "proposal")
_CLOSED_STAGES = ("won", "lost")


def _view(row):
    if isinstance(row, PurchaseUnit):
        return row.to_dict()
    values = {}
    for column in row.__table__.columns:
        if column.key in ("tenant_id", "conversion_digest", "quote_digest"):
            continue
        value = getattr(row, column.key)
        if isinstance(value, datetime):
            value = (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()
        elif isinstance(value, Decimal):
            value = str(value)
        values[column.key] = value
    return values


class CrmCore:
    def __init__(self, db: Session, tenant_id: int):
        if type(tenant_id) is not int or tenant_id <= 0 or current_tenant_id() != tenant_id:
            raise CrmError("缺少有效企业范围", 403)
        if owned_tenant_id() != tenant_id:
            raise CrmError("缺少已授权企业范围", 403)
        if not tenant_filter_installed():
            raise CrmError("企业数据隔离服务未启用", 503)
        self.db = db
        self.tenant_id = tenant_id

    def _query(self, model):
        query = self.db.query(model).filter(model.tenant_id == self.tenant_id)
        if model is PurchaseUnit:
            query = query.filter(PurchaseUnit.is_active.is_(True))
        return query

    def _get(self, model, identity, *, lock=False):
        identity = record_id(identity)
        if lock:
            # The first write locks this record on PostgreSQL and reserves the SQLite
            # writer before reading its state. A retried command sees the committed receipt.
            stmt = update(model).where(model.id == identity, model.tenant_id == self.tenant_id)
            self.db.execute(
                stmt.values(id=model.id, updated_at=model.updated_at).execution_options(
                    synchronize_session=False
                )
            )
        row = self._query(model).filter(model.id == identity).populate_existing().one_or_none()
        if row is None:
            raise CrmError("记录不存在", 404)
        return row

    def _save(self, row):
        self.db.add(row)
        self.db.flush()
        return row

    @staticmethod
    def _model(resource):
        if resource not in _MODELS:
            raise CrmError("记录类型不存在", 404)
        return _MODELS[resource]

    def get_record(self, resource, identity):
        return _view(self._get(self._model(resource), identity))

    def list_records(
        self,
        resource,
        *,
        page=1,
        per_page=30,
        q="",
        customer_id=None,
        opportunity_id=None,
        lead_id=None,
    ):
        model = self._model(resource)
        page, per_page = record_id(page), record_id(per_page)
        if per_page > 100 or page > 10**7:
            raise CrmError("分页参数超出范围")
        query = self._query(model)
        if q:
            keyword = text_field({"q": q}, "q", 200)
            if keyword:
                query = query.filter(
                    or_(
                        *(
                            getattr(model, name).contains(keyword, autoescape=True)
                            for name in _SEARCH[model]
                        )
                    )
                )
        for key, value in (
            ("customer_id", customer_id),
            ("opportunity_id", opportunity_id),
            ("lead_id", lead_id),
        ):
            if value is not None:
                column = getattr(model, key, None)
                if column is None:
                    if (resource, key) not in (
                        ("customers", "customer_id"),
                        ("opportunities", "opportunity_id"),
                        ("leads", "lead_id"),
                    ):
                        raise CrmError(f"{resource} 不支持 {key} 条件")
                    column = model.id
                query = query.filter(column == record_id(value))
        total = query.count()
        rows = query.order_by(model.id.desc()).limit(per_page).offset((page - 1) * per_page).all()
        return {
            "data": [_view(row) for row in rows],
            "total": total,
            "page": page,
            "per_page": per_page,
        }

    def summary(self):
        opportunities = self._query(CrmOpportunity)
        return {
            "leads": self._query(CrmLead).count(),
            "customers": self._query(PurchaseUnit).count(),
            "contacts": self._query(CrmContact).count(),
            "open_opportunities": opportunities.filter(
                CrmOpportunity.stage.in_(_OPEN_STAGES)
            ).count(),
            "won_opportunities": opportunities.filter(CrmOpportunity.stage == "won").count(),
            "due_followups": self._query(CrmFollowup)
            .filter(CrmFollowup.next_at <= datetime.now(UTC), CrmFollowup.completed_at.is_(None))
            .count(),
        }

    def _customer(self, data, *, reuse):
        name = text_field(data, "customer_name", 255, required=True)
        values = {
            "tenant_id": self.tenant_id,
            "unit_name": name,
            "is_active": True,
            "contact_person": text_field(data, "contact_person", 100),
            "contact_phone": text_field(data, "contact_phone", 50),
            "address": text_field(data, "contact_address", 500),
        }
        # The ERP natural key serializes conversions from different leads with the
        # same company. Do not start an independent customer transaction.
        dialect = self.db.get_bind().dialect.name
        insert = pg_insert if dialect == "postgresql" else sqlite_insert
        stmt = (
            insert(PurchaseUnit)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["tenant_id", "unit_name"])
            .returning(PurchaseUnit.id)
        )
        created_id = self.db.execute(stmt).scalar_one_or_none()
        if created_id is not None:
            record = self._get(PurchaseUnit, created_id)
            record_customer_creation(self.db, record)
            return record
        existing = self._query(PurchaseUnit).filter(PurchaseUnit.unit_name == name).one_or_none()
        if not reuse or existing is None:
            raise CrmError("客户名称已存在或客户已停用", 409)
        return existing

    def create(self, resource, payload):
        self._model(resource)
        if not isinstance(payload, dict):
            raise CrmError("请求必须为对象")
        if "request_id" not in payload:
            return self._create_record(resource, payload)
        try:
            request_id = str(UUID(str(payload["request_id"])))
        except ValueError as exc:
            raise CrmError("request_id 必须是 UUID") from exc
        values = {key: value for key, value in payload.items() if key != "request_id"}
        book = SessionBook(self.db)
        module, tenant = f"crm.create.{resource}", str(self.tenant_id)
        # The host claim and receipt are written in the same transaction as the row.
        # A losing concurrent request waits for the winning transaction to finish.
        with self.db.begin_nested():
            try:
                claimed = book.claim_key(module, tenant, request_id, digest(values), request_id)
            except TaskLifecycleError as exc:
                raise CrmError("请求编号已用于不同的资料", 409) from exc
            if claimed:
                return self.get_record(resource, book.get(module, tenant, claimed)["record_id"])
            result = self._create_record(resource, values)
            book.put(module, tenant, request_id, {"record_id": result["id"]})
            return result

    def _create_record(self, resource, payload):
        if resource == "customers":
            return _view(self._customer(payload, reuse=False))
        if resource == "leads":
            row = CrmLead(
                tenant_id=self.tenant_id,
                name=text_field(payload, "name", 200, required=True),
                company=text_field(payload, "company", 255),
                contact_name=text_field(payload, "contact_name", 100),
                phone=text_field(payload, "phone", 50),
                source=text_field(payload, "source", 100),
            )
        elif resource == "followups":
            row = self._followup(payload)
        else:
            customer = self._get(PurchaseUnit, payload.get("customer_id"))
            if resource == "contacts":
                row = CrmContact(
                    tenant_id=self.tenant_id,
                    customer_id=customer.id,
                    name=text_field(payload, "name", 100, required=True),
                    phone=text_field(payload, "phone", 50),
                    title=text_field(payload, "title", 100),
                    email=text_field(payload, "email", 254),
                )
            else:
                row = CrmOpportunity(
                    tenant_id=self.tenant_id,
                    customer_id=customer.id,
                    name=text_field(payload, "name", 200, required=True),
                    amount=amount_field(payload.get("amount", 0)),
                )
        return _view(self._save(row))

    def update_record(self, resource, identity, payload):
        editable = {
            "leads": {"name": 200, "company": 255, "contact_name": 100, "phone": 50, "source": 100},
            "contacts": {"name": 100, "phone": 50, "title": 100, "email": 254},
            "opportunities": {"name": 200},
        }
        if resource not in editable:
            raise CrmError("此类资料有专用处理入口")
        expected = record_id(payload.get("expected_version"))
        row = self._get(self._model(resource), identity, lock=True)
        if row.version != expected:
            raise CrmError("资料已更新，请刷新后重新编辑", 409)
        if resource == "leads" and row.status == "converted":
            raise CrmError("线索已经转化，请更正客户、联系人或商机资料", 409)
        if resource == "opportunities" and row.stage in _CLOSED_STAGES:
            raise CrmError("商机已关闭", 409)
        if "customer_id" in payload and (
            resource == "leads" or record_id(payload["customer_id"]) != row.customer_id
        ):
            raise CrmError("不能变更记录所属客户", 409)
        values = {
            key: text_field(payload, key, limit, required=key == "name")
            for key, limit in editable[resource].items()
            if key in payload
        }
        if resource == "opportunities" and "amount" in payload:
            values["amount"] = amount_field(payload["amount"])
        if not values:
            raise CrmError("缺少可修改的资料字段")
        for key, value in values.items():
            setattr(row, key, value)
        self.db.flush()
        return _view(row)

    def _followup(self, payload):
        lead = self._get(CrmLead, payload["lead_id"], lock=True) if payload.get("lead_id") else None
        opportunity = (
            self._get(CrmOpportunity, payload["opportunity_id"])
            if payload.get("opportunity_id")
            else None
        )
        customer_id = record_id(payload["customer_id"]) if payload.get("customer_id") else None
        if lead and opportunity and lead.id != opportunity.lead_id:
            raise CrmError("跟进线索与商机不匹配")
        if lead and lead.status == "converted" and opportunity is None:
            opportunity = self._query(CrmOpportunity).filter_by(lead_id=lead.id).one()
        if opportunity and opportunity.lead_id is not None and lead is None:
            lead = self._get(CrmLead, opportunity.lead_id)
        linked_id = opportunity.customer_id if opportunity else (lead.customer_id if lead else None)
        if customer_id is not None and linked_id != customer_id and (lead or opportunity):
            raise CrmError("跟进客户与线索或商机不匹配")
        customer_id = linked_id or customer_id
        if customer_id:
            self._get(PurchaseUnit, customer_id)
        elif not lead:
            raise CrmError("请选择线索、客户或商机")
        return CrmFollowup(
            tenant_id=self.tenant_id,
            lead_id=lead.id if lead else None,
            customer_id=customer_id,
            opportunity_id=opportunity.id if opportunity else None,
            content=text_field(payload, "content", 8000, required=True),
            next_action=text_field(payload, "next_action", 500),
            next_at=due_date(payload.get("next_at")),
        )

    def complete_followup(self, identity):
        row = self._get(CrmFollowup, identity, lock=True)
        if row.next_at is None and not row.next_action:
            raise CrmError("本条跟进没有待完成事项", 409)
        if row.completed_at is None:
            row.completed_at = datetime.now(UTC)
            self.db.flush()
        return _view(row)

    def convert_lead(self, identity, payload):
        lead = self._get(CrmLead, identity, lock=True)
        customer_id = record_id(payload["customer_id"]) if payload.get("customer_id") else None
        name = text_field(payload, "customer_name", 255) or lead.company or lead.name
        opportunity_name = text_field(payload, "opportunity_name", 200) or lead.name
        amount = amount_field(payload.get("amount", 0))
        fingerprint = digest([customer_id, name, opportunity_name, format(amount, ".2f")])
        if lead.status == "converted":
            if fingerprint != lead.conversion_digest:
                raise CrmError("该线索已按其他参数转化", 409)
            customer = self._get(PurchaseUnit, lead.customer_id)
            contact = self._get(CrmContact, lead.contact_id) if lead.contact_id else None
            opportunity = self._query(CrmOpportunity).filter_by(lead_id=lead.id).one()
        else:
            if customer_id:
                customer = self._get(PurchaseUnit, customer_id, lock=True)
                if payload.get("customer_name") and customer.unit_name != name:
                    raise CrmError("客户编号与名称不匹配")
            else:
                customer = self._customer(
                    {
                        "customer_name": name,
                        "contact_person": lead.contact_name,
                        "contact_phone": lead.phone,
                    },
                    reuse=True,
                )
                customer = self._get(PurchaseUnit, customer.id, lock=True)
            contact = None
            if lead.contact_name:
                # A matching telephone number and name identify an existing contact.
                if lead.phone:
                    contact = (
                        self._query(CrmContact)
                        .filter_by(
                            customer_id=customer.id, name=lead.contact_name, phone=lead.phone
                        )
                        .order_by(CrmContact.id)
                        .first()
                    )
                if contact is None:
                    contact = self._save(
                        CrmContact(
                            tenant_id=self.tenant_id,
                            customer_id=customer.id,
                            name=lead.contact_name,
                            phone=lead.phone,
                        )
                    )
            opportunity = self._save(
                CrmOpportunity(
                    tenant_id=self.tenant_id,
                    lead_id=lead.id,
                    customer_id=customer.id,
                    name=opportunity_name,
                    amount=amount,
                )
            )
            lead.customer_id, lead.contact_id = customer.id, contact.id if contact else None
            lead.status, lead.conversion_digest = "converted", fingerprint
            self.db.execute(
                update(CrmFollowup)
                .where(CrmFollowup.tenant_id == self.tenant_id, CrmFollowup.lead_id == lead.id)
                .values(customer_id=customer.id, opportunity_id=opportunity.id)
            )
            self.db.flush()
        return {
            "lead": _view(lead),
            "customer": _view(customer),
            "contact": _view(contact) if contact else None,
            "opportunity": _view(opportunity),
        }

    def advance_opportunity(self, identity, payload, *, allow_quote_cancellation=False):
        stage = text_field(payload, "stage", 16, required=True)
        if stage not in (*_OPEN_STAGES, *_CLOSED_STAGES):
            raise CrmError("未知商机阶段")
        opportunity = self._get(CrmOpportunity, identity, lock=True)
        if stage == opportunity.stage:
            return _view(opportunity)
        if opportunity.stage in _CLOSED_STAGES:
            raise CrmError("商机已关闭", 409)
        if stage in _OPEN_STAGES and _OPEN_STAGES.index(stage) < _OPEN_STAGES.index(
            opportunity.stage
        ):
            raise CrmError("商机阶段不能回退", 409)
        if stage == "won":
            raise CrmError("请选择并确认成交报价版本", 409)
        if opportunity.quote_id is not None and stage == "lost":
            if not allow_quote_cancellation:
                raise CrmError("作废关联报价需要销售订单权限", 403)
            with self.db.begin_nested():
                self._cancel_other_quotes(opportunity, selected=None)
        opportunity.stage = stage
        self.db.flush()
        return _view(opportunity)

    def _versions(self, opportunity):
        return self._query(CrmQuoteVersion).filter_by(opportunity_id=opportunity.id)

    def _quote_view(self, opportunity, version, *, detail=False, lock=False, seal=False):
        order = self._get(SalesOrder, version.order_id, lock=lock)
        rows = sorted(order.items, key=lambda line: line.id)
        if (version.opportunity_id != opportunity.id or not order.customer_id or not rows
                or order.total_amount is None
                or any(line.unit_price is None or line.amount is None for line in rows)
                or any(line.tenant_id != self.tenant_id or line.order_id != order.id for line in rows)):
            raise CrmError("订单与报价来源不一致", 409)
        signature = digest([
            self.tenant_id, opportunity.id, opportunity.lead_id, opportunity.customer_id,
            version.version, version.request_digest, order.id, order.order_no, order.customer_id,
            order.customer_name, order.currency, format(order.total_amount, ".2f"),
            [[line.id, line.product_id, line.product_name, line.unit, line.specification,
              format(line.quantity, ".4f"), format(line.unit_price, ".4f"), format(line.amount, ".2f")]
             for line in rows],
        ])
        book = SessionBook(self.db)
        key = ("crm.quote", str(self.tenant_id), str(version.id))
        if seal:
            book.put(*key, {"digest": signature})
        saved = book.get(*key).get("digest")
        if (saved and saved != signature) or (lock and not saved):
            raise CrmError("原报价与商机或订单不符，须复核", 409)
        result = {**order.to_dict(), "version": version.version, "quote_digest": saved}
        if detail:
            result["items"] = [line.to_dict() for line in rows]
        return result

    def list_quotes(self, identity):
        opportunity = self._get(CrmOpportunity, identity)
        versions = self._versions(opportunity).order_by(CrmQuoteVersion.version.desc()).all()
        return {"data": [self._quote_view(opportunity, v) for v in versions], "total": len(versions)}

    def get_quote(self, identity, *, settlement=False):
        opportunity = self._get(CrmOpportunity, identity)
        version = self._versions(opportunity).filter_by(order_id=opportunity.quote_id).one_or_none()
        if version is None:
            raise CrmError("此商机暂无报价", 404)
        quote = self._quote_view(opportunity, version, detail=True)
        if settlement:
            quote["settlement"] = self._settlement(opportunity, quote)
        return quote

    def _settlement(self, opportunity, quote):
        from app.application.sales.payment_verification import verified_sales_payment_total
        from app.db.models import ReceivableAllocation
        from sqlalchemy import func

        def paid(deal, receipt):
            if not receipt["quote_digest"] or deal.stage != "won":
                return False
            order = self._get(SalesOrder, deal.quote_id)
            return (order.state == STATE_CONFIRMED and order.total_amount == deal.amount > 0
                    and order.currency == quote["currency"] and order.customer_id == quote["customer_id"]
                    and verified_sales_payment_total(self.db, self.tenant_id, order) == deal.amount)

        verified = paid(opportunity, quote)
        previous = None
        if verified:
            # Order numbers and draft creation order are not a chronology of payments.
            receipts = self._query(ReceivableAllocation).filter_by(reference_type="payment", status="paid")
            last = func.max(ReceivableAllocation.allocated_at)
            current = receipts.filter_by(sales_order_id=opportunity.quote_id).with_entities(last).scalar()
            if not current:
                raise CrmError("回款缺少原始时间", 409)
            prior = receipts.with_entities(
                ReceivableAllocation.sales_order_id.label("order_id"), last.label("paid_at")
            ).group_by(ReceivableAllocation.sales_order_id).subquery()
            earlier = self._query(CrmOpportunity).filter_by(
                customer_id=opportunity.customer_id, stage="won"
            ).join(prior, prior.c.order_id == CrmOpportunity.quote_id).filter(
                prior.c.paid_at < current
            ).order_by(prior.c.paid_at.desc(), CrmOpportunity.id.desc())
            for deal in earlier:
                if paid(deal, self.get_quote(deal.id)):
                    previous = deal.quote_id
                    break
        return {"payment_verified": verified, "previous_paid_order_id": previous,
                "repurchase_verified": previous is not None}

    def quote_opportunity(self, identity, payload):
        fields = quote_fields(payload)
        fingerprint = digest(fields)
        base = payload.get("base_version", 0)
        base = 0 if type(base) is int and base == 0 else record_id(base)
        if base >= 2**31 - 1:
            raise CrmError("基础报价版本超出范围")
        opportunity = self._get(CrmOpportunity, identity, lock=True)
        links = {"customer_id": opportunity.customer_id, "lead_id": opportunity.lead_id,
                 "opportunity_id": opportunity.id}
        if set(payload) - links.keys() - {"items", "currency", "base_version"} or any(
            k in payload and record_id(payload[k]) != value for k, value in links.items()
        ):
            raise CrmError("报价对象与商机不符", 409)
        versions = self._versions(opportunity)
        version = versions.filter_by(version=base + 1).one_or_none()
        if version is not None:
            if version.request_digest != fingerprint:
                raise CrmError("此版本的报价内容已变化，请刷新后修订", 409)
            return {
                "opportunity": _view(opportunity),
                "quote": self._quote_view(opportunity, version, detail=True, lock=True),
            }
        if opportunity.stage in _CLOSED_STAGES:
            raise CrmError("商机已关闭", 409)
        latest = versions.order_by(CrmQuoteVersion.version.desc()).first()
        if base != (latest.version if latest else 0):
            raise CrmError("基础报价版本不存在或已经过期", 409)
        customer = self._get(PurchaseUnit, opportunity.customer_id, lock=True)
        # Resolve the ERP sales customer from the purchasing-unit master using
        # the same bridge as the sales module. Its numeric id is a distinct key.
        result = SalesAppService().quote(
            {**fields, "customer_name": customer.unit_name}, db=self.db
        )
        if not result.get("success"):
            raise CrmError(result.get("message") or "报价失败")
        order_id = result["data"]["id"]
        version = self._save(
            CrmQuoteVersion(
                tenant_id=self.tenant_id,
                opportunity_id=opportunity.id,
                order_id=order_id,
                version=base + 1,
                request_digest=fingerprint,
            )
        )
        opportunity.quote_id, opportunity.stage = order_id, "proposal"
        self.db.flush()
        return {"opportunity": _view(opportunity), "quote": self._quote_view(opportunity, version, detail=True, seal=True)}

    def _cancel_other_quotes(self, opportunity, selected):
        lifecycle = SalesLifecycleService(self.db, tenant_id=self.tenant_id)
        for version in self._versions(opportunity).order_by(CrmQuoteVersion.version).all():
            if version.order_id == selected:
                continue
            order = self._quote_view(opportunity, version, lock=True)
            if order["state"] == STATE_CONFIRMED:
                raise CrmError("另一报价版本已在 ERP 确认，请核对成交单", 409)
            try:
                lifecycle.cancel(order["id"])
            except SalesLifecycleError as exc:
                raise CrmError(str(exc), 409) from exc

    def confirm_quote(self, identity, version, *, binding=None):
        opportunity = self._get(CrmOpportunity, identity, lock=True)
        selected = self._versions(opportunity).filter_by(version=record_id(version)).one_or_none()
        if selected is None:
            raise CrmError("报价版本不存在", 404)
        quote = self._quote_view(opportunity, selected, detail=True, lock=True)
        if binding is not None and (type(binding.get("order_id")) is not int or binding != {
            "order_id": selected.order_id, "quote_digest": quote["quote_digest"]
        }):
            raise CrmError("确认内容不属于此报价版本", 409)
        if opportunity.stage == "won" and opportunity.quote_id == selected.order_id:
            # Serialize the current-state receipt with ERP cancellation in the caller's transaction.
            if quote["state"] != STATE_CONFIRMED:
                raise CrmError(
                    "已保留历史成交记录，关联销售单当前未确认，请核对原订单",
                    409,
                    details={
                        "code": "crm_quote_confirmation_conflict",
                        "opportunity_stage": opportunity.stage,
                        "order_id": selected.order_id,
                        "order_state": quote["state"],
                        "quote_version": selected.version,
                    },
                )
            return {"opportunity": _view(opportunity), "quote": quote}
        if opportunity.stage in _CLOSED_STAGES:
            raise CrmError("商机已关闭", 409)
        with self.db.begin_nested():
            self._cancel_other_quotes(opportunity, selected.order_id)
            result = SalesAppService().confirm(selected.order_id, db=self.db)
            if not result.get("success"):
                raise CrmError(result.get("message") or "确认报价失败", 409)
            order = self._get(SalesOrder, selected.order_id)
            opportunity.quote_id, opportunity.stage, opportunity.amount = (
                order.id,
                "won",
                order.total_amount,
            )
            self.db.flush()
        return {"opportunity": _view(opportunity), "quote": self._quote_view(opportunity, selected, detail=True)}
