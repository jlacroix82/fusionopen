"""Split a deterministic pytest collection evenly across Windows CI runners."""


def pytest_addoption(parser):
    parser.addoption("--ci-part", type=int, required=True, choices=(1, 2, 3))


def pytest_collection_modifyitems(config, items):
    # Round-robin spreads each test module across all three machines.
    offset = config.getoption("--ci-part") - 1
    other = [item for i, item in enumerate(items) if i % 3 != offset]
    items[:] = items[offset::3]
    config.hook.pytest_deselected(items=other)
