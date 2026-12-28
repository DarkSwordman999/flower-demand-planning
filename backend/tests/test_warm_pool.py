from floraplan.services.warm_pool import WarmForecastPool


class FakeExecutor:
    def __init__(self, **options):
        self.options = options
        self.closed = False

    def map(self, fn, jobs):
        assert not self.closed
        return map(fn, jobs)

    def shutdown(self, **kwargs):
        self.closed = True


class FakeTimer:
    def __init__(self, interval, callback, args):
        self.interval = interval
        self.callback = callback
        self.args = args
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.callback(*self.args)


def test_warm_pool_reuse_idle_and_stale_timer():
    made = []
    timers = []

    def factory(**options):
        item = FakeExecutor(**options)
        made.append(item)
        return item

    def timer(*args, **kwargs):
        item = FakeTimer(*args, **kwargs)
        timers.append(item)
        return item

    p = WarmForecastPool(factory, timer)
    assert p.map(abs, [-1, -2], 4, 60) == [1, 2]
    assert p.map(abs, [-3], 4, 60) == [3]
    assert len(made) == 1 and timers[0].cancelled
    timers[0].fire()  # stale callback must not close a reused pool
    assert not made[0].closed
    timers[1].fire()
    assert made[0].closed
    assert p.map(abs, [-4], 2, 60) == [4]
    assert len(made) == 2
    p.shutdown()
    assert made[1].closed


def test_spawn_pool_reuse_real_processes():
    p = WarmForecastPool()
    try:
        assert p.map(sum, [[1, 2], [3, 4]], 2, 60) == [3, 7]
        assert p.map(sum, [[9, 8]], 2, 60) == [17]
    finally:
        p.shutdown()
