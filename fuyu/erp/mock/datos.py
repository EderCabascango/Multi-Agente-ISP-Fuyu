"""Datos y reglas del ERP simulado. Todo en memoria; `reiniciar()` vuelve al estado inicial."""

import math
import unicodedata
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable

from fuyu.erp.contrato import (
    AuditoriaIn,
    Cobertura,
    DecisionPago,
    EstadoCuenta,
    Factura,
    HorarioInstalacion,
    Incidente,
    OrdenInstalacion,
    OrdenInstalacionIn,
    Pago,
    PagoIn,
    Plan,
    Prospecto,
    ProspectoIn,
    Servicio,
    Ticket,
    TicketIn,
    UltimoPago,
    UsuarioERP,
)

UTC = timezone.utc
RADIO_COBERTURA_M = 1500


class Conflicto(Exception):
    pass


class NoExiste(Exception):
    pass


class Invalido(Exception):
    pass


def _normal(texto: str) -> str:
    sin_acentos = "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")
    return " ".join(sin_acentos.lower().split())


def _distancia_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class BaseErp:
    def __init__(self, hoy: Callable[[], date] = date.today):
        self._hoy = hoy
        self.reiniciar()

    def hoy(self) -> date:
        return self._hoy()

    def ahora(self) -> datetime:
        return datetime.combine(self.hoy(), datetime.min.time(), tzinfo=UTC) + timedelta(hours=15)

    # ---------- datos de ejemplo ----------

    def reiniciar(self) -> None:
        h = self.hoy()
        self.planes = [
            Plan(id=1, nombre="Hogar 50", velocidad_mbps=50, precio_mensual=Decimal("18.00"), tipo="hogar"),
            Plan(id=2, nombre="Hogar 100", velocidad_mbps=100, precio_mensual=Decimal("25.00"), tipo="hogar"),
            Plan(id=3, nombre="Hogar 200", velocidad_mbps=200, precio_mensual=Decimal("35.00"), tipo="hogar"),
            Plan(id=4, nombre="Empresa 300", velocidad_mbps=300, precio_mensual=Decimal("79.00"), tipo="empresa",
                 descripcion="IP fija y soporte prioritario"),
            Plan(id=5, nombre="Hogar 20 (descontinuado)", velocidad_mbps=20, precio_mensual=Decimal("12.00"),
                 tipo="hogar", vigente=False),
        ]
        # (nap, zona, lat, lon, puertos libres)
        self.naps = [
            ("NAP-LAT-01", "Latacunga Centro", -0.9333, -78.6167, 6),
            ("NAP-SAL-02", "Salcedo", -1.0467, -78.5917, 0),  # sin puertos libres
            ("NAP-PUJ-01", "Pujilí", -0.9567, -78.6758, 3),
        ]
        self.clientes: dict[int, dict[str, Any]] = {
            1: dict(codigo="C-0001", nombre="María Pérez", cedula="1802345678", telefonos=["593982892471"],
                    direccion="Av. Amazonas 12-34", zona="Latacunga Centro", estado="activo"),
            2: dict(codigo="C-0002", nombre="Juan Pérez", cedula="1712345670", telefonos=["593991111111"],
                    direccion="Calle Quito 5-10", zona="Latacunga Centro", estado="activo"),
            3: dict(codigo="C-0003", nombre="Juan Pérez Andrade", cedula="0501234567", telefonos=["593992222222"],
                    direccion="Barrio San Juan s/n", zona="Salcedo", estado="suspendido"),
            4: dict(codigo="C-0004", nombre="Carlos Toapanta", cedula="0509876543", telefonos=["593993333333"],
                    direccion="Sector El Calvario", zona="Pujilí", estado="activo"),
            5: dict(codigo="C-0005", nombre="Rosas del Cotopaxi S.A.", cedula="0591234567001",
                    telefonos=["593994444444"], direccion="Km 5 vía Salcedo", zona="Latacunga Centro", estado="activo"),
        }
        plan = {p.id: p for p in self.planes}
        self.servicios: dict[int, dict[str, Any]] = {
            1: dict(plan=plan[2], estado="activo", ip="10.20.1.15", onu_serial="ZTEG0001", nap="NAP-LAT-01"),
            2: dict(plan=plan[1], estado="activo", ip="10.20.1.16", onu_serial="ZTEG0002", nap="NAP-LAT-01"),
            3: dict(plan=plan[2], estado="suspendido_por_deuda", ip="10.20.2.20", onu_serial="ZTEG0003",
                    nap="NAP-SAL-02", suspendido_desde=self.ahora() - timedelta(days=9)),
            4: dict(plan=plan[1], estado="suspendido_tecnico", ip="10.20.3.8", onu_serial="ZTEG0004", nap="NAP-PUJ-01",
                    suspendido_desde=self.ahora() - timedelta(days=1)),
            5: dict(plan=plan[4], estado="activo", ip="190.10.20.30", onu_serial="ZTEG0005", nap="NAP-LAT-01"),
        }
        self.facturas: dict[int, list[Factura]] = {}
        self._sig_factura = 1

        def fac(cliente: int, meses_atras: int, monto: str, pagada: bool = False):
            venc = h - timedelta(days=30 * meses_atras - 5)
            f = Factura(
                id=self._sig_factura, numero=f"001-{self._sig_factura:06d}", periodo=f"{venc:%Y-%m}",
                emision=venc - timedelta(days=15), vencimiento=venc, monto=Decimal(monto),
                saldo=Decimal("0.00") if pagada else Decimal(monto),
                estado="pagada" if pagada else ("vencida" if venc < h else "pendiente"),
            )
            self._sig_factura += 1
            self.facturas.setdefault(cliente, []).append(f)

        fac(1, 2, "35.00", pagada=True); fac(1, 1, "35.00"); fac(1, 0, "35.00")          # debe 2 (1 vencida)
        fac(2, 1, "18.00", pagada=True); fac(2, 0, "18.00", pagada=True)                  # al día
        fac(3, 3, "35.00"); fac(3, 2, "35.00"); fac(3, 1, "35.00")                        # 3 vencidas
        fac(4, 1, "18.00", pagada=True)                                                   # al día
        fac(5, 1, "79.00", pagada=True); fac(5, 0, "79.00")
        self.ultimos_pagos = {
            1: UltimoPago(fecha=h - timedelta(days=40), monto=Decimal("35.00")),
            2: UltimoPago(fecha=h - timedelta(days=8), monto=Decimal("18.00")),
        }
        self.pagos: dict[int, Pago] = {}
        self.tickets: dict[int, Ticket] = {}
        self.prospectos: dict[int, Prospecto] = {}
        self.ordenes: dict[int, OrdenInstalacion] = {}
        self.auditoria: list[dict[str, Any]] = []
        self.incidentes = [
            Incidente(id=1, zona="Salcedo", descripcion="Corte de fibra troncal en Salcedo",
                      inicio=self.ahora() - timedelta(hours=3), estimado_resolucion=self.ahora() + timedelta(hours=2))
        ]
        self.usuarios = {
            "token-admin": UsuarioERP(id=1, nombre="Wladimir (admin)", rol="administrador",
                                      permisos=["clientes.leer", "estado_cuenta.leer", "pagos.registrar",
                                                "pagos.aprobar", "reportes.leer", "red.leer"]),
            "token-cobrador": UsuarioERP(id=2, nombre="Lucía (cobranza)", rol="cobrador",
                                         permisos=["clientes.leer", "estado_cuenta.leer", "pagos.registrar"]),
        }
        self.eventos: list[dict[str, Any]] = []   # lo que el ERP real enviaría por webhook
        self.idempotencia: dict[str, Any] = {}
        self._sig = dict(pago=1, ticket=1, prospecto=1, orden=1, auditoria=1)

    def _siguiente(self, clave: str) -> int:
        n = self._sig[clave]
        self._sig[clave] += 1
        return n

    # ---------- clientes ----------

    def _resumen(self, cid: int) -> dict[str, Any]:
        return {"id": cid, **deepcopy(self.clientes[cid])}

    def buscar_clientes(self, telefono: str | None, cedula: str | None, nombre: str | None) -> list[dict[str, Any]]:
        if not (telefono or cedula or nombre):
            raise Invalido("Indique al menos uno: telefono, cedula o nombre")
        res = []
        for cid, c in self.clientes.items():
            if telefono and not any("".join(ch for ch in t if ch.isdigit()) == "".join(ch for ch in telefono if ch.isdigit())
                                    for t in c["telefonos"]):
                continue
            if cedula and c["cedula"] != cedula.strip():
                continue
            if nombre and not all(tok in _normal(c["nombre"]) for tok in _normal(nombre).split()):
                continue
            res.append(self._resumen(cid))
        return res[:10]

    def cliente(self, cid: int) -> dict[str, Any]:
        self._cliente(cid)
        return self._resumen(cid)

    def _cliente(self, cid: int) -> dict[str, Any]:
        if cid not in self.clientes:
            raise NoExiste("Cliente no encontrado")
        return self.clientes[cid]

    def estado_cuenta(self, cid: int) -> EstadoCuenta:
        self._cliente(cid)
        h = self.hoy()
        pend = sorted((f for f in self.facturas.get(cid, []) if f.saldo > 0), key=lambda f: f.vencimiento)
        impagas_vencidas = [f for f in pend if f.vencimiento < h]
        futuras = [f.vencimiento for f in pend if f.vencimiento >= h]
        return EstadoCuenta(
            cliente_id=cid,
            deuda_total=sum((f.saldo for f in pend), Decimal("0.00")),
            facturas_pendientes=[f.model_copy() for f in pend],
            dias_mora=(h - impagas_vencidas[0].vencimiento).days if impagas_vencidas else 0,
            proximo_vencimiento=min(futuras) if futuras else None,
            ultimo_pago=self.ultimos_pagos.get(cid),
        )

    def servicio(self, cid: int) -> Servicio:
        c = self._cliente(cid)
        s = self.servicios.get(cid)
        if s is None:
            raise NoExiste("El cliente no tiene servicio")
        return Servicio(cliente_id=cid, zona=c["zona"], **s)

    # ---------- planes y cobertura ----------

    def planes_vigentes(self) -> list[Plan]:
        return [p for p in self.planes if p.vigente]

    def cobertura(self, latitud: float | None, longitud: float | None, sector: str | None) -> Cobertura:
        if (latitud is None) != (longitud is None):
            raise Invalido("latitud y longitud van juntas")
        if latitud is None and not sector:
            raise Invalido("Indique latitud y longitud, o un sector")
        if latitud is not None:
            cercana = min(
                ((_distancia_m(latitud, longitud, n[2], n[3]), n) for n in self.naps if n[4] > 0),
                default=None, key=lambda x: x[0],
            )
            if cercana is None or cercana[0] > RADIO_COBERTURA_M:
                return Cobertura(hay_cobertura=False, observacion="Fuera del área de cobertura actual")
            dist, nap = cercana
            return self._cobertura_en(nap[1], nap[0], int(dist))
        zona = next((n for n in self.naps if _normal(sector) in _normal(n[1]) or _normal(n[1]) in _normal(sector)), None)
        if zona is None:
            return Cobertura(hay_cobertura=False, observacion="No reconocemos ese sector")
        if zona[4] == 0:
            return Cobertura(hay_cobertura=False, zona=zona[1], observacion="Sector cubierto pero sin puertos libres: lista de espera")
        return self._cobertura_en(zona[1], zona[0], None)

    def _cobertura_en(self, zona: str, nap: str, distancia: int | None) -> Cobertura:
        planes = [p.id for p in self.planes_vigentes() if p.tipo == "hogar" or zona == "Latacunga Centro"]
        return Cobertura(hay_cobertura=True, zona=zona, nap_cercana=nap, distancia_m=distancia, planes_ids=planes)

    # ---------- pagos ----------

    def buscar_pagos(self, banco: str | None, nro_transaccion: str | None, cliente_id: int | None) -> list[Pago]:
        res = list(self.pagos.values())
        if banco:
            res = [p for p in res if _normal(p.banco) == _normal(banco)]
        if nro_transaccion:
            res = [p for p in res if p.nro_transaccion == nro_transaccion]
        if cliente_id is not None:
            res = [p for p in res if p.cliente_id == cliente_id]
        return res

    def registrar_pago(self, d: PagoIn) -> Pago:
        self._cliente(d.cliente_id)
        existente = self.buscar_pagos(d.banco, d.nro_transaccion, None)
        if existente:
            raise Conflicto(f"Ya existe el pago {existente[0].id} con ese banco y número de transacción")
        pago = Pago(id=self._siguiente("pago"), estado="pendiente_validacion", creado=self.ahora(), **d.model_dump())
        self.pagos[pago.id] = pago
        return pago

    def decidir_pago(self, pago_id: int, d: DecisionPago) -> Pago:
        pago = self.pagos.get(pago_id)
        if pago is None:
            raise NoExiste("Pago no encontrado")
        if pago.estado != "pendiente_validacion":
            raise Conflicto(f"El pago ya está {pago.estado}")
        if d.accion == "rechazar":
            if not d.motivo:
                raise Invalido("Al rechazar se debe indicar el motivo")
            pago.estado, pago.motivo_rechazo = "rechazado", d.motivo
            self._evento("pago.rechazado", pago.cliente_id, {"pago_id": pago.id, "motivo": d.motivo})
        else:
            pago.estado = "aprobado"
            reactivado = self._aplicar_pago(pago)
            self._evento("pago.aprobado", pago.cliente_id, {"pago_id": pago.id, "monto": float(pago.monto)})
            if reactivado:
                self._evento("servicio.reactivado", pago.cliente_id, {})
        pago.decidido_por = d.usuario
        return pago

    def _aplicar_pago(self, pago: Pago) -> bool:
        """Abona a las facturas más antiguas. Devuelve True si el servicio se reactivó."""
        restante = pago.monto
        for f in sorted(self.facturas.get(pago.cliente_id, []), key=lambda f: f.vencimiento):
            if restante <= 0:
                break
            if f.saldo > 0:
                abono = min(f.saldo, restante)
                f.saldo -= abono
                restante -= abono
                if f.saldo == 0:
                    f.estado = "pagada"
        self.ultimos_pagos[pago.cliente_id] = UltimoPago(fecha=pago.fecha_pago, monto=pago.monto)
        serv = self.servicios.get(pago.cliente_id)
        if serv and serv["estado"] == "suspendido_por_deuda" and self.estado_cuenta(pago.cliente_id).dias_mora == 0:
            serv["estado"], serv["suspendido_desde"] = "activo", None
            self.clientes[pago.cliente_id]["estado"] = "activo"
            return True
        return False

    def _evento(self, tipo: str, cliente_id: int | None, datos: dict[str, Any]) -> None:
        self.eventos.append({"id": f"evt-{len(self.eventos) + 1}", "tipo": tipo, "ocurrido": self.ahora().isoformat(),
                             "cliente_id": cliente_id, "datos": datos})

    # ---------- tickets e incidentes ----------

    def crear_ticket(self, d: TicketIn) -> Ticket:
        self._cliente(d.cliente_id)
        t = Ticket(id=self._siguiente("ticket"), estado="abierto", creado=self.ahora(), **d.model_dump(exclude={"origen"}))
        self.tickets[t.id] = t
        return t

    def ticket(self, ticket_id: int) -> Ticket:
        if ticket_id not in self.tickets:
            raise NoExiste("Ticket no encontrado")
        return self.tickets[ticket_id]

    def incidentes_en(self, zona: str | None) -> list[Incidente]:
        return [i for i in self.incidentes if not zona or _normal(i.zona) == _normal(zona)]

    # ---------- ventas ----------

    def crear_prospecto(self, d: ProspectoIn) -> Prospecto:
        if d.plan_id is not None and d.plan_id not in {p.id for p in self.planes}:
            raise Invalido("El plan indicado no existe")
        p = Prospecto(id=self._siguiente("prospecto"), creado=self.ahora(), **d.model_dump())
        self.prospectos[p.id] = p
        return p

    def horarios_instalacion(self, zona: str, desde: date | None) -> list[HorarioInstalacion]:
        """Dos ventanas por día hábil (09:00-11:00 y 14:00-16:00), a partir de mañana, sin las ya tomadas."""
        z = next((n[1] for n in self.naps if _normal(zona) in _normal(n[1]) or _normal(n[1]) in _normal(zona)), None)
        if z is None:
            return []
        ecuador = timezone(timedelta(hours=-5))
        tomadas = {o.fecha_visita for o in self.ordenes.values() if o.fecha_visita}
        dia, res = max(desde or self.hoy() + timedelta(days=1), self.hoy() + timedelta(days=1)), []
        while len(res) < 8 and dia < self.hoy() + timedelta(days=15):
            if dia.weekday() < 5:
                for h in (9, 14):
                    ini = datetime(dia.year, dia.month, dia.day, h, tzinfo=ecuador)
                    if ini not in tomadas:
                        res.append(HorarioInstalacion(zona=z, inicio=ini, fin=ini + timedelta(hours=2)))
            dia += timedelta(days=1)
        return res[:8]

    def crear_orden(self, d: OrdenInstalacionIn) -> OrdenInstalacion:
        if d.prospecto_id not in self.prospectos:
            raise NoExiste("Prospecto no encontrado")
        if d.plan_id not in {p.id for p in self.planes_vigentes()}:
            raise Invalido("El plan no existe o ya no está vigente")
        if d.fecha_visita and d.fecha_visita in {o.fecha_visita for o in self.ordenes.values()}:
            raise Conflicto("Ese horario de instalación ya fue tomado")
        o = OrdenInstalacion(
            id=self._siguiente("orden"), estado="agendada" if d.fecha_visita else "pendiente", creado=self.ahora(),
            **d.model_dump(),
        )
        self.ordenes[o.id] = o
        return o

    # ---------- usuarios y auditoría ----------

    def usuario(self, token: str | None) -> UsuarioERP:
        u = self.usuarios.get((token or "").removeprefix("Bearer ").strip())
        if u is None:
            raise NoExiste("Usuario no autenticado")
        return u

    def registrar_auditoria(self, d: AuditoriaIn) -> dict[str, Any]:
        reg = {"id": self._siguiente("auditoria"), "creado": self.ahora(), **d.model_dump()}
        self.auditoria.append(reg)
        return reg
