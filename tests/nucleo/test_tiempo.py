from datetime import datetime, timedelta, timezone

from fuyu.nucleo.tiempo import UTC, a_local, a_utc, fecha_humana, local, parsear_momento


def test_ecuador_es_utc_menos_5():
    assert local(2026, 11, 13, 10, 0) == datetime(2026, 11, 13, 15, 0, tzinfo=UTC)
    assert a_local(datetime(2026, 11, 13, 15, 0, tzinfo=UTC)).utcoffset() == timedelta(hours=-5)


def test_fecha_sin_zona_se_toma_como_local():
    assert a_utc(datetime(2026, 11, 13, 10, 0)) == datetime(2026, 11, 13, 15, 0, tzinfo=UTC)


def test_fecha_con_zona_se_respeta():
    madrid = timezone(timedelta(hours=1))
    assert a_utc(datetime(2026, 11, 13, 16, 0, tzinfo=madrid)) == datetime(2026, 11, 13, 15, 0, tzinfo=UTC)


def test_fecha_humana_en_espanol():
    assert fecha_humana(local(2026, 11, 13, 10, 0)) == "viernes 13 de noviembre, 10:00"
    assert fecha_humana(local(2026, 11, 11, 9, 30)) == "miércoles 11 de noviembre, 09:30"
    # 23:30 en Ecuador ya es el día siguiente en UTC; la etiqueta debe seguir en el día local.
    assert fecha_humana(datetime(2026, 11, 14, 4, 30, tzinfo=UTC)) == "viernes 13 de noviembre, 23:30"


def test_parsear_momento():
    assert parsear_momento("2026-11-13") == datetime(2026, 11, 13, 5, 0, tzinfo=UTC)
    assert parsear_momento("2026-11-13", fin_de_dia=True) == datetime(2026, 11, 14, 5, 0, tzinfo=UTC)
    assert parsear_momento("2026-11-13T10:00") == datetime(2026, 11, 13, 15, 0, tzinfo=UTC)
    assert parsear_momento("2026-11-13T15:00:00Z") == datetime(2026, 11, 13, 15, 0, tzinfo=UTC)
    # '+' sin codificar en la URL llega como espacio
    assert parsear_momento("2026-11-13T10:00:00 00:00") == datetime(2026, 11, 13, 10, 0, tzinfo=UTC)
