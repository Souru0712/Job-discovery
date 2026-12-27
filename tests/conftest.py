"""Options for all tests."""


def pytest_addoption(parser):
    parser.addoption("--every-step", action="store_true", help="failure injection: interrupt every scenario at every step, instead of two scenarios once per distinct state")
