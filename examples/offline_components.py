"""契约样例的内存替身。仅返回固定样本，不提供真正的独占、持久化、传输或调度。"""

from dataclasses import replace
from math import isfinite
from uuid import uuid4
from weakref import WeakSet

from examples.shared_models import sample_details
from kmdr import engine as api

_DETAILS = sample_details()
_ACCOUNT = api.AccountView("fixture", "active", 20.0)


class OfflineEngine(api.KmdrEngine):
    _instances = None

    async def __aenter__(self):
        self._instances = {}
        self._plans = WeakSet()
        self._batches = {}
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self._plans.clear()
        self._batches.clear()
        self._instances = None

    def get(self, cls):
        if self._instances is None:
            raise api.BusinessError(11)
        if cls not in self._instances:
            self._instances[cls] = cls(self._plans, self._batches) if issubclass(cls, Downloads) else cls()
        return self._instances[cls]


class Login(api.Authenticator):
    async def authenticate(self, request):
        return api.AuthResult(api.AccountRef(), api.Verification.ONLINE, _ACCOUNT)


class Catalog(api.Cataloger):
    async def catalog(self, request, auth):
        await auth()
        return api.CatalogPage((_DETAILS.book,), request.page, 1)


class Details(api.Lister):
    async def list(self, request, auth):
        await auth()
        return api.BookDetails(request.book or _DETAILS.book, _DETAILS.volumes[:1])


class Accounts(api.AccountManager):
    async def status(self, request):
        return replace(_ACCOUNT, warnings=(api.Notice.SAVE_FAILED,))

    async def list(self, request):
        return api.AccountListResult((_ACCOUNT,), _ACCOUNT.available_mb)

    async def refresh(self, request):
        account = replace(_ACCOUNT, username="unknown", available_mb=None, warnings=(api.Notice.REFRESH_FAILED,))
        return api.AccountListResult((account, _ACCOUNT), None, (api.Notice.SAVE_FAILED,))

    async def add(self, request):
        return api.OperationResult(True)

    async def remove(self, request):
        return api.OperationResult(True)

    async def update(self, request):
        return api.OperationResult(True)

    async def use(self, request):
        return api.OperationResult(True)


class Config(api.Configurer):
    async def read(self):
        return api.ConfigView("https://mock.invalid", format="epub")

    async def set_options(self, request):
        return api.OperationResult(True)

    async def unset(self, request):
        return api.OperationResult(True)

    async def clear(self, request):
        return api.OperationResult(True)

    async def set_base_url(self, request):
        return api.OperationResult(True)


class Downloads(api.Downloader):
    """模拟所选目标均已存在。各策略共享本作用域的计划集合与已提交的只读结果。"""

    def __init__(self, plans, batches):
        self._plans = plans
        self._batches = batches

    async def plan(self, account, details, selection, options):
        if selection.ids is not None and not selection.ids.issubset(v.id for v in details.volumes):
            raise api.BusinessError(41, diagnostic="selection")
        chosen = tuple(v for v in details.volumes if selection.ids is None or v.id in selection.ids)
        check = api.QuotaCheck(sum(v.size for v in chosen), _ACCOUNT.available_mb)
        plan = api.DownloadPlan(api.DownloadPlanView(details.book, chosen, ".", options.format or "epub", "refer", False, (), chosen, 0, check))
        self._plans.add(plan)
        return plan

    async def submit(self, plan):
        if not isinstance(plan, api.DownloadPlan) or plan not in self._plans:
            raise api.InvalidPlanError()
        if not plan.view.selected:
            return api.SubmissionResult(None)
        batch_id = uuid4().hex
        skipped = tuple(api.VolumeResult(v, api.VolumeState.SKIPPED, skip_reason=api.SkipReason.EXISTS) for v in plan.view.skipped)
        summary = api.BatchSummary(selected=len(plan.view.selected), skipped=len(skipped))
        result = api.BatchResult(batch_id, api.BatchState.SUCCEEDED, skipped, summary)
        snapshot = api.BatchSnapshot(batch_id, result.state, summary, skipped=skipped, result=result)
        self._batches[batch_id] = snapshot
        return api.SubmissionResult(snapshot)

    def get_batch(self, batch_id):
        if batch_id not in self._batches:
            raise api.RecordUnavailableError()
        return self._batches[batch_id]

    def get_task(self, task_id):
        raise api.RecordUnavailableError()

    async def watch(self, batch_id, *, min_interval=0.25):
        if not isfinite(min_interval) or min_interval < 0:
            raise api.BusinessError(41, diagnostic="min_interval")
        yield self.get_batch(batch_id)

    async def wait(self, batch_id):
        return self.get_batch(batch_id).result

    async def cancel_batch(self, batch_id):
        return self.get_batch(batch_id)

    async def _download_volume(self, task, context):
        raise AssertionError("本示例不应执行下载")
