from __future__ import annotations

from contextvars import ContextVar
from functools import partial
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

from anyio import create_task_group, to_thread

from ._pycrdt import Transaction as _Transaction

if TYPE_CHECKING:
    from ._base import BaseDoc
    from ._doc import Doc


_callback_exceptions: ContextVar[list[BaseException]] = ContextVar("callback_exceptions")


class Transaction:
    """
    A read-write transaction that can be used to mutate a document.
    It must be used with a context manager (see [Doc.transaction()][pycrdt.Doc.transaction]):
    ```py
    with doc.transaction():
        ...
    ```
    """

    _doc: Doc
    _txn: _Transaction | None
    _leases: int
    _origin: Any
    _origin_hash: int | None
    _timeout: float

    def __init__(
        self,
        doc: Doc,
        _txn: _Transaction | None = None,
        *,
        origin: Any = None,
        timeout: float | None = None,
    ) -> None:
        self._doc = doc
        self._txn = _txn
        self._leases = 0
        self._origin = origin
        if origin is None:
            self._origin_hash = None
        else:
            self._origin_hash = hash_origin(origin)
        self._timeout = -1 if timeout is None else timeout

    def __enter__(self, _acquire_transaction: bool = True) -> Self:
        if self._txn is None:
            acquire_lock = self._doc._allow_multithreading and _acquire_transaction
            if acquire_lock and not self._doc._txn_lock.acquire(timeout=self._timeout):
                raise TimeoutError("Could not acquire transaction")
            try:
                if self._origin_hash is not None:
                    self._txn = self._doc._doc.create_transaction_with_origin(self._origin_hash)
                    self._doc._origins[self._origin_hash] = self._origin
                else:
                    self._txn = self._doc._doc.create_transaction()
            except BaseException:
                if acquire_lock:
                    self._doc._txn_lock.release()
                raise
        self._leases += 1
        self._doc._txn = self
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self._leases -= 1
        # only drop the transaction when exiting root context manager
        # since nested transactions reuse the root transaction
        if self._leases == 0:
            assert self._txn is not None
            read_only = isinstance(self, ReadTransaction)
            try:
                if not read_only:
                    try:
                        token = _callback_exceptions.set(self._doc._exceptions)
                        try:
                            self._txn.commit()
                        finally:
                            _callback_exceptions.reset(token)
                            # Drain errors before releasing the transaction, even
                            # when commit propagates an uncaught callback error.
                            exceptions = tuple(self._doc._exceptions)
                            self._doc._exceptions.clear()
                    finally:
                        # unregister the origin even if an observer callback raised
                        # an exception that is not caught (e.g. KeyboardInterrupt)
                        origin_hash = self._txn.origin()
                        if origin_hash is not None:
                            del self._doc._origins[origin_hash]
                    if exceptions:
                        raise BaseExceptionGroup("Observer callback error", exceptions)
            finally:
                evicted: list[BaseDoc] = []
                try:
                    self._txn.drop()
                    self._txn = None
                    self._doc._txn = None
                    if not read_only:
                        # before another thread can access the subdocuments
                        self._doc._forget_removed_subdocs(evicted)
                finally:
                    if not read_only and self._doc._allow_multithreading:
                        self._doc._txn_lock.release()
                    # Weakref callbacks and finalizers can open another transaction.
                    evicted.clear()

    async def __aenter__(self, _acquire_transaction: bool = True) -> Self:
        if self._leases:
            if self._doc._task_group is None:
                raise RuntimeError("Already in a non-async transaction")
            return self.__enter__(_acquire_transaction)

        task_group = create_task_group()
        self.__enter__(_acquire_transaction)
        try:
            self._doc._task_group = await task_group.__aenter__()
        except BaseException:
            assert self._txn is not None
            try:
                self._txn.drop()
            finally:
                self._txn = None
                self._leases = 0
                self._doc._txn = None
                if self._origin_hash is not None:
                    self._doc._origins.pop(self._origin_hash, None)
                if _acquire_transaction and self._doc._allow_multithreading:
                    self._doc._txn_lock.release()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        try:
            self.__exit__(exc_type, exc_val, exc_tb)
        except BaseException:
            if self._leases == 0:
                # exit the task group even if exiting the transaction failed,
                # e.g. because of observer callback errors
                await self._exit_task_group(exc_type, exc_val, exc_tb)
            raise
        if self._leases == 0:
            return await self._exit_task_group(exc_type, exc_val, exc_tb)
        return None

    async def _exit_task_group(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        assert self._doc._task_group is not None
        try:
            return await self._doc._task_group.__aexit__(exc_type, exc_val, exc_tb)
        finally:
            self._doc._task_group = None

    @property
    def origin(self) -> Any:
        """
        The origin of the transaction.

        Raises:
            RuntimeError: No current transaction.
        """
        if self._txn is None:
            raise RuntimeError("No current transaction")

        origin_hash = self._txn.origin()
        if origin_hash is None:
            return None

        return self._doc._origins.get(origin_hash, origin_hash)


class NewTransaction(Transaction):
    """
    A read-write transaction that can be used to mutate a document.
    It can be used with a context manager or an async context manager
    (see [Doc.new_transaction()][pycrdt.Doc.new_transaction]):
    ```py
    with doc.new_transaction():
        ...

    async with doc.new_transaction():
        ...
    ```
    """

    async def __aenter__(self) -> Self:  # type: ignore[override]
        if self._doc._allow_multithreading:
            if not await to_thread.run_sync(
                partial(self._doc._txn_lock.acquire, timeout=self._timeout), abandon_on_cancel=True
            ):
                raise TimeoutError("Could not acquire transaction")
        else:
            await self._doc._txn_async_lock.acquire()
        try:
            return await super().__aenter__(_acquire_transaction=False)
        except BaseException:
            if self._doc._allow_multithreading:
                self._doc._txn_lock.release()
            else:
                self._doc._txn_async_lock.release()
            raise

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        try:
            return await super().__aexit__(exc_type, exc_val, exc_tb)
        finally:
            if not self._doc._allow_multithreading:
                self._doc._txn_async_lock.release()


class ReadTransaction(Transaction):
    """
    A read-only transaction that cannot be used to mutate a document.
    It is only usable during the observer callback that created it.
    """


def hash_origin(origin: Any) -> int:
    try:
        return hash(origin)
    except Exception:
        raise TypeError("Origin must be hashable")
