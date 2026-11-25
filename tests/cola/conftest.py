import fakeredis
import pytest
from fastapi.testclient import TestClient

from fuyu.cola import ColaRedis, get_cola
from fuyu.main import app


@pytest.fixture
def redis_falso():
    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture
def cola(redis_falso):
    return ColaRedis(redis_falso, particiones=4, max_intentos=3)


@pytest.fixture
def con_cola(cola):
    """La app encola en Redis (falso) en vez de procesar en el mismo proceso."""
    app.dependency_overrides[get_cola] = lambda: cola
    yield cola
    app.dependency_overrides.pop(get_cola, None)
