from datetime import datetime

from dominio.configuracion import ConfiguracionReglas
from dominio.errores import LimiteDiarioError, RecursoNoDisponibleError, ReservaNoActivaError
from dominio.espacios import partes_en_conflicto
from dominio.eventos import LIBERADA, OCUPADA, EventoCalendario, ObservadorCalendario
from dominio.franja import Franja
from dominio.politicas import EstadoReserva, PoliticaCancelacion
from dominio.reserva import TIPOS_RESERVA, Reserva, VistaReserva


class CalendarioRecurso:
    """Protege: no hay solapes y nadie tiene más de 2 reservas al día en el recurso."""

    def __init__(self, id_recurso: str, version: int = 0):
        self.id_recurso = id_recurso
        self.version = version
        self._reservas: list[Reserva] = []
        self._bloqueos: list[Franja] = []
        self._observadores: dict[str, list[ObservadorCalendario]] = {OCUPADA: [], LIBERADA: []}
        self._pendientes: list[EventoCalendario] = []

    def suscribir(self, evento: str, observador: ObservadorCalendario) -> None:
        self._observadores[evento].append(observador)

    def _avisar(self, tipo: str, reserva: Reserva) -> None:
        self._pendientes.append(EventoCalendario(tipo, self.id_recurso, reserva.franja, reserva.parte, reserva.id_solicitante))

    def publicar_eventos(self) -> None:
        """Entrega los avisos después de que el cambio quedó guardado."""
        pendientes, self._pendientes = self._pendientes, []
        for evento in pendientes:
            for observador in list(self._observadores[evento.tipo]):
                observador.notificar(evento)

    def _conflictos(self, franja: Franja, parte: str) -> list[Reserva]:
        return [r for r in self._reservas
                if r.activa and r.franja.se_solapa(franja) and partes_en_conflicto(r.parte, parte)]

    def _bloqueada(self, franja: Franja) -> bool:
        return any(b.se_solapa(franja) for b in self._bloqueos)

    def esta_libre(self, franja: Franja, parte: str = "unica") -> bool:
        return not self._bloqueada(franja) and not self._conflictos(franja, parte)

    def reservas_del_dia(self, id_solicitante: str, dia) -> int:
        return sum(1 for r in self._reservas
                   if r.activa and r.id_solicitante == id_solicitante and r.franja.inicio.date() == dia)

    def reservar(self, reserva: Reserva, rol) -> list[VistaReserva]:
        if self._bloqueada(reserva.franja):
            raise RecursoNoDisponibleError(f"{self.id_recurso} está bloqueado en {reserva.franja}")
        conflictos = self._conflictos(reserva.franja, reserva.parte)
        hora = reserva.franja.inicio.time()
        if conflictos and not all(c.puede_ser_desplazada_por(rol, hora) for c in conflictos):
            raise RecursoNoDisponibleError(f"{self.id_recurso} no está disponible en {reserva.franja}")
        limite = ConfiguracionReglas().max_reservas_por_dia
        if self.reservas_del_dia(reserva.id_solicitante, reserva.franja.inicio.date()) >= limite:
            raise LimiteDiarioError(f"{reserva.id_solicitante} ya tiene {limite} reservas en {self.id_recurso} ese día")
        for c in conflictos:
            c.marcar_desplazada()
        self._reservas.append(reserva)
        self._avisar(OCUPADA, reserva)
        return [c.vista() for c in conflictos]

    def cancelar(self, id_reserva: str, ahora: datetime, politica: PoliticaCancelacion = None) -> VistaReserva:
        reserva = self._buscar(id_reserva)
        if not reserva.activa:
            raise ReservaNoActivaError(f"La reserva {id_reserva} ya está en estado {reserva.estado.value}")
        reserva.procesar_cancelacion(ahora, politica)
        self._avisar(LIBERADA, reserva)
        return reserva.vista()

    def aplicar_bloqueo(self, franja: Franja) -> None:
        self._bloqueos.append(franja)

    def _buscar(self, id_reserva: str) -> Reserva:
        for r in self._reservas:
            if r.id_reserva == id_reserva:
                return r
        raise ReservaNoActivaError(f"La reserva {id_reserva} no existe en {self.id_recurso}")

    def obtener(self, id_reserva: str) -> VistaReserva:
        return self._buscar(id_reserva).vista()

    def reservas_activas(self) -> tuple[VistaReserva, ...]:
        return tuple(r.vista() for r in self._reservas if r.activa)

    def a_dict(self) -> dict:
        return {
            "id_recurso": self.id_recurso,
            "version": self.version,
            "reservas": [{"id": r.id_reserva, "parte": r.parte, "inicio": r.franja.inicio.isoformat(),
                          "duracion": r.franja.duracion_min, "solicitante": r.id_solicitante, "tipo": r.tipo,
                          "garantia": r.requiere_garantia, "estado": r.estado.value} for r in self._reservas],
            "bloqueos": [{"inicio": b.inicio.isoformat(), "duracion": b.duracion_min} for b in self._bloqueos],
        }

    @classmethod
    def desde_dict(cls, datos: dict) -> "CalendarioRecurso":
        cal = cls(datos["id_recurso"], datos["version"])
        for r in datos["reservas"]:
            franja = Franja(datetime.fromisoformat(r["inicio"]), r["duracion"])
            cal._reservas.append(TIPOS_RESERVA[r["tipo"]](r["id"], cal.id_recurso, r["parte"], franja,
                                                           r["solicitante"], r["garantia"], EstadoReserva(r["estado"])))
        for b in datos["bloqueos"]:
            cal._bloqueos.append(Franja(datetime.fromisoformat(b["inicio"]), b["duracion"]))
        return cal
