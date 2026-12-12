"""默认测试禁止解封独立盲测金标。"""


def pytest_addoption(parser):
    parser.addoption("--run-heldout", action="store_true", default=False,
                     help="仅在独立盲测验收获授权后启用")
