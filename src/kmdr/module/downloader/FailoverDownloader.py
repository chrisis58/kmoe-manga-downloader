import asyncio
from typing import Callable, Optional

from kmdr.core.bases import DOWNLOADER
from kmdr.core.console import debug, info
from kmdr.core.context import CredentialPoolContext
from kmdr.core.error import LoginError, NoCandidateCredentialError, QuotaExceededError
from kmdr.core.pool import PooledCredential
from kmdr.core.structure import Credential, CredentialStatus
from kmdr.kmoe.models import BookInfo, VolInfo

from .base import BaseDownloader


@DOWNLOADER.register(
    hasvalues={"use_pool": True},
    order=-99,  # 确保优先匹配
)
class FailoverDownloader(BaseDownloader, CredentialPoolContext):
    """实现了故障转移的下载器，根据用户选择的下载方法，委托给具体的下载器实现。"""

    def __init__(self, method: int, num_workers: int = 8, per_cred_ratio: float = 1.0, *args, **kwargs):
        super().__init__(*args, num_workers=num_workers, per_cred_ratio=per_cred_ratio, **kwargs)

        if not (0.0 < per_cred_ratio <= 1.0):
            info("每个凭证分配的任务比例 `per_cred_ratio` 必须在 (0.0, 1.0] 范围内，已自动调整为默认值 1.0")
            per_cred_ratio = 1.0

        self._num_workers_per_cred = max(1, int(num_workers * per_cred_ratio))
        debug("每个凭证的最大并发任务数:", self._num_workers_per_cred)

        self._refresh_semaphore = asyncio.Semaphore(max(1, self._num_workers_per_cred // 3))

        if method not in (1, 2):
            debug("未知的下载方法，默认使用 ReferViaDownloader。")

        if method == 2:
            from .DirectDownloader import DirectDownloader

            self._delegate: BaseDownloader = DirectDownloader(*args, num_workers=num_workers, per_cred_ratio=per_cred_ratio, **kwargs)
        else:
            # 默认使用 ReferViaDownloader
            from .ReferViaDownloader import ReferViaDownloader

            self._delegate: BaseDownloader = ReferViaDownloader(*args, num_workers=num_workers, per_cred_ratio=per_cred_ratio, **kwargs)

    async def download(self, cred: Credential, book: BookInfo, volumes: list[VolInfo]):
        with self._console.status("同步凭证池状态..."):
            candidates = self._pool.pooled_refresh_candidates()

            if candidates:
                debug("发现", len(candidates), "个凭证需要同步。")

                tasks = [self.__refresh_cred(p_cred, self._refresh_semaphore) for p_cred in candidates]

                results = await asyncio.gather(*tasks, return_exceptions=True)

                for res in results:
                    if isinstance(res, Exception):
                        debug("凭证同步失败:", res)

        try:
            await super().download(cred, book, volumes)
        finally:
            # 持久化更新后的凭证池状态
            try:
                self._configurer.update()
            except OSError as e:
                info(f"[yellow]保存凭证池失败：{e}[/yellow]")

    def _avai_quota(self, cred: Credential) -> Optional[float]:
        """计算当前凭证池中，包含指定凭证在内的可用额度总和。"""
        candidates = [pc for pc in self._pool.active_creds if pc.username != cred.username]
        if not cred.quota_known or any(not pc.quota_known for pc in candidates):
            return None
        pooled_avai = sum(pc.quota_remaining for pc in candidates)
        return cred.quota_remaining + pooled_avai

    async def _download(
        self,
        cred: Credential,
        book: BookInfo,
        volume: VolInfo,
        quota_deduct_callback: Optional[Callable[[bool], None]] = None,
        progress_callback: Optional[Callable[..., None]] = None,
    ):
        """使用凭证池中的账号下载指定的卷，遇到额度不足或登录失效时自动切换账号继续下载。"""
        required_size = volume.size or 0.0

        attempts = 0

        for pooled_cred in self._pool.get_tiered_candidates(preferred_cred=cred, max_workers=self._num_workers_per_cred):
            debug("尝试使用账号", pooled_cred.username, "下载卷", volume.name)
            async with pooled_cred.download_semaphore:
                attempts += 1

                if pooled_cred.inner.quota_known and pooled_cred.quota_remaining < required_size:
                    await self.__refresh_cred(pooled_cred, self._refresh_semaphore)
                    # 如果当前凭证余额不足以支付下载，跳过
                    if pooled_cred.inner.quota_known and pooled_cred.quota_remaining < required_size:
                        debug("账号", pooled_cred.username, "余额不足，跳过。需要", required_size, "MB，剩余", pooled_cred.quota_remaining, "MB")
                        continue

                if pooled_cred.status == CredentialStatus.INVALID:
                    continue

                try:
                    with pooled_cred.quota_transaction(required_size) as tx_finalize:
                        if not tx_finalize:
                            debug("账号", pooled_cred.username, "无法预留额度，跳过。")
                            continue

                        def deduct_callback(success: bool):
                            if quota_deduct_callback:
                                quota_deduct_callback(success)
                            if tx_finalize:
                                tx_finalize(success)

                        # 委托具体的下载器实现下载
                        await self._delegate._download(
                            pooled_cred.inner,
                            book,
                            volume,
                            quota_deduct_callback=deduct_callback,
                            progress_callback=progress_callback,
                        )
                        return

                except QuotaExceededError:
                    pooled_cred.status = CredentialStatus.QUOTA_EXCEEDED
                    info(f"[yellow]账号 {pooled_cred.username} 提示额度不足，正在同步状态...[/yellow]")

                    # 在判断是否额度全部用尽前，先尝试同步状态
                    await self.__refresh_cred(pooled_cred, self._refresh_semaphore)

                    if pooled_cred.status != CredentialStatus.ACTIVE:
                        info(f"账号 {pooled_cred.username} 状态已变更为 {pooled_cred.status}，跳过。")
                        continue

                    if not pooled_cred.inner.quota_known or pooled_cred.quota_remaining < 0.1:
                        pooled_cred.status = CredentialStatus.QUOTA_EXCEEDED
                    else:
                        info(f"账号 {pooled_cred.username} 更新后余额 {pooled_cred.quota_remaining:.2f}MB，仍不足以支付 ({required_size:.2f}MB)")

                    continue

                except LoginError:
                    info(f"账号 {pooled_cred.username} 登录失效。")
                    pooled_cred.status = CredentialStatus.INVALID
                    continue

                except Exception:
                    info(f"下载卷 {volume.name} 时，账号 {pooled_cred.username} 遇到无法处理的异常。")
                    raise

        raise NoCandidateCredentialError(f"尝试了 {attempts} 次，无可用的凭证进行下载。")

    async def __refresh_cred(self, pooled_cred: PooledCredential, semaphore: asyncio.Semaphore) -> None:
        """更新指定 PooledCredential 的状态信息"""
        from kmdr.module.authenticator.utils import check_status

        if pooled_cred.is_recently_synced():
            debug("账号", pooled_cred.username, "最近已同步，使用缓存数据。")
            return

        try:
            async with pooled_cred.update_lock:
                # 双重检查
                if pooled_cred.is_recently_synced():
                    debug("账号", pooled_cred.username, "已被同步，跳过请求。")
                    return

                debug("正在从服务器同步账号", pooled_cred.username, "的状态...")

                async with semaphore:
                    new_info = await check_status(
                        session=self._session,
                        console=self._console,
                        username=pooled_cred.username,
                        cookies=pooled_cred.cookies,
                    )

                pooled_cred.update_cred(new_info, force=True)
                remaining = f"{pooled_cred.quota_remaining:.2f} MB" if pooled_cred.inner.quota_known else "未知"
                debug("账号", pooled_cred.username, "同步完成。剩余额度:", remaining)
                return
        except LoginError:
            pooled_cred.status = CredentialStatus.INVALID
            info(f"账号 {pooled_cred.username} 登录失效，跳过。")
        except Exception as e:
            info(f"[yellow]同步账号 {pooled_cred.username} 失败，保留原有状态继续：{e}[/yellow]")
