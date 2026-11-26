from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

from fuyu.agentes.asistente import modelos as _modelos_asistente  # noqa: F401
from fuyu.agentes.pagos import modelos as _modelos_pagos  # noqa: F401
from fuyu.conocimiento import modelos as _modelos_conocimiento  # noqa: F401
from fuyu.erp import modelos as _modelos_erp  # noqa: F401
from fuyu.orquestador import modelos as _modelos_orquestador  # noqa: F401
from fuyu.agentes.ventas import modelos as _modelos_ventas  # noqa: F401
from fuyu.gateway import modelos as _modelos_gateway  # noqa: F401
from fuyu.identidad import modelos as _modelos_identidad  # noqa: F401
from fuyu.nucleo import modelos as _modelos_nucleo  # noqa: F401
from fuyu.canales.whatsapp import modelos as _modelos_whatsapp  # noqa: F401  (registra las tablas en Base.metadata)
from fuyu.nucleo.config import get_settings
from fuyu.nucleo.db import Base

config = context.config
if config.config_file_name and config.attributes.get("configurar_logging", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    return config.attributes.get("database_url") or get_settings().database_url


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_url())
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
