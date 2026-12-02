from typing import Any

import pytest
from app.core.uow import SqlAlchemyUnitOfWork


class _FakeAsyncSession:
    def __init__(self, *, fail_on_commit: bool = False) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.fail_on_commit = fail_on_commit
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        if self.fail_on_commit:
            raise RuntimeError("commit failed")
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1

    async def close(self) -> None:
        self.closed = True


class _FakeRepoA:
    def __init__(self, session: Any) -> None:
        self.session = session

    def save(self, value: str) -> None:
        self.session.add(("repo_a", value))


class _FakeRepoB:
    def __init__(self, session: Any) -> None:
        self.session = session

    def save(self, value: str) -> None:
        self.session.add(("repo_b", value))


@pytest.mark.unit
async def test_uow_commits_multi_repository_work_atomically() -> None:
    fake_session = _FakeAsyncSession()
    uow = SqlAlchemyUnitOfWork(session_factory=lambda: fake_session)  # type: ignore[arg-type]

    async with uow:
        repo_a = _FakeRepoA(uow.session)
        repo_b = _FakeRepoB(uow.session)
        repo_a.save("order-1")
        repo_b.save("reservation-1")
        await uow.commit()

    assert fake_session.added == [("repo_a", "order-1"), ("repo_b", "reservation-1")]
    assert fake_session.commits == 1
    assert fake_session.rollbacks == 0
    assert fake_session.closed is True


@pytest.mark.unit
async def test_uow_rolls_back_and_closes_when_exception_occurs() -> None:
    fake_session = _FakeAsyncSession()
    uow = SqlAlchemyUnitOfWork(session_factory=lambda: fake_session)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="boom"):
        async with uow:
            _FakeRepoA(uow.session).save("order-1")
            raise RuntimeError("boom")

    assert fake_session.commits == 0
    assert fake_session.rollbacks == 1
    assert fake_session.closed is True


@pytest.mark.unit
async def test_uow_rolls_back_if_exited_without_explicit_commit() -> None:
    fake_session = _FakeAsyncSession()
    uow = SqlAlchemyUnitOfWork(session_factory=lambda: fake_session)  # type: ignore[arg-type]

    async with uow:
        _FakeRepoA(uow.session).save("uncommitted")

    assert fake_session.commits == 0
    assert fake_session.rollbacks == 1
    assert fake_session.closed is True


@pytest.mark.unit
async def test_uow_supports_explicit_rollback_before_completion() -> None:
    fake_session = _FakeAsyncSession()
    uow = SqlAlchemyUnitOfWork(session_factory=lambda: fake_session)  # type: ignore[arg-type]

    async with uow:
        _FakeRepoA(uow.session).save("discarded")
        await uow.rollback()

        with pytest.raises(RuntimeError, match="already been rolled back"):
            _ = uow.session

        with pytest.raises(RuntimeError, match="already been rolled back"):
            await uow.commit()

        with pytest.raises(RuntimeError, match="already been rolled back"):
            await uow.rollback()

    assert fake_session.rollbacks == 1
    assert fake_session.commits == 0
    assert fake_session.closed is True

    with pytest.raises(RuntimeError, match="reused"):
        async with uow:
            pass


@pytest.mark.unit
async def test_uow_cannot_commit_twice_or_reuse_after_completion() -> None:
    fake_session = _FakeAsyncSession()
    uow = SqlAlchemyUnitOfWork(session_factory=lambda: fake_session)  # type: ignore[arg-type]

    async with uow:
        _FakeRepoA(uow.session).save("order-1")
        await uow.commit()

        with pytest.raises(RuntimeError, match="already"):
            await uow.commit()

        with pytest.raises(RuntimeError, match="already"):
            await uow.rollback()

        with pytest.raises(RuntimeError, match="already"):
            _ = uow.session

    with pytest.raises(RuntimeError, match="reused"):
        async with uow:
            pass


@pytest.mark.unit
async def test_uow_commit_failure_rolls_back_closes_and_prevents_reuse() -> None:
    fake_session = _FakeAsyncSession(fail_on_commit=True)
    uow = SqlAlchemyUnitOfWork(session_factory=lambda: fake_session)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="commit failed"):
        async with uow:
            _FakeRepoA(uow.session).save("order-1")
            await uow.commit()

    assert fake_session.commits == 0
    assert fake_session.rollbacks == 1
    assert fake_session.closed is True

    with pytest.raises(RuntimeError, match="reused"):
        async with uow:
            pass


@pytest.mark.unit
def test_uow_session_outside_context_raises_runtime_error() -> None:
    fake_session = _FakeAsyncSession()
    uow = SqlAlchemyUnitOfWork(session_factory=lambda: fake_session)  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="active UnitOfWork context"):
        _ = uow.session
