import pytest
from sdk_helpers import clients


@pytest.fixture(autouse=True)
async def close_sdk_clients():
    yield
    while clients:
        await clients.pop().close()
