from sessions import InMemorySessionStore


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make_store(clock=None):
    return InMemorySessionStore("test-secret", ttl_seconds=60, clock=clock or FakeClock())


def test_cookie_resolves_to_its_user():
    store = make_store()
    assert store.user_for(store.create(user_id=7)) == 7


def test_tampered_cookie_is_rejected():
    store = make_store()
    session_id, _, _ = store.create(user_id=7).partition(".")
    assert store.user_for(f"{session_id}.forged") is None


def test_session_expires_after_ttl():
    clock = FakeClock()
    store = make_store(clock)
    cookie = store.create(user_id=7)
    clock.now = 60
    assert store.user_for(cookie) is None


def test_end_all_for_signs_out_every_session_of_a_user():
    store = make_store()
    first, second = store.create(user_id=7), store.create(user_id=7)
    other = store.create(user_id=8)
    store.end_all_for(7)
    assert store.user_for(first) is None
    assert store.user_for(second) is None
    assert store.user_for(other) == 8
