import threading
from collections import deque

from casos_de_uso.puertos import ColaMensajes, Notificador, PasarelaPagos, Trazador
from dominio.configuracion import ConfiguracionReglas
from dominio.notificaciones import Aviso, EstadoAviso


class ColaEnMemoria(ColaMensajes):
    """Cola con temas y cola de mensajes muertos."""

    def __init__(self):
        self._temas: dict[str, deque] = {}
        self.muertos: list[dict] = []
        self._candado = threading.Lock()

    def publicar(self, tema, mensaje):
        with self._candado:
            self._temas.setdefault(tema, deque()).append(dict(mensaje))

    def recibir(self, tema):
        with self._candado:
            cola = self._temas.get(tema)
            return cola.popleft() if cola else None

    def devolver(self, tema, mensaje):
        with self._candado:
            self._temas.setdefault(tema, deque()).append(mensaje)

    def a_muertos(self, mensaje):
        with self._candado:
            self.muertos.append(mensaje)

    def pendientes(self, tema) -> int:
        with self._candado:
            return len(self._temas.get(tema, ()))


class NotificadorCorreoInstitucional(Notificador):
    """Adaptador del puerto Notificador para Campus Norte (antes era Abstract Factory)."""

    def __init__(self, traza: Trazador):
        self.traza = traza
        self.caido = False

    def enviar(self, destinatario, mensaje):
        if self.caido:
            raise ConnectionError("proveedor de correo caído")
        self.traza.paso(f"   [Correo institucional -> {destinatario}] {mensaje}")


class NotificadorMensajeTexto(Notificador):
    """Adaptador del puerto Notificador para Campus Sur."""

    def __init__(self, traza: Trazador):
        self.traza = traza
        self.caido = False
        self.numeros_invalidos: set[str] = set()

    def enviar(self, destinatario, mensaje):
        if self.caido:
            raise ConnectionError("proveedor de mensajes de texto caído")
        if destinatario in self.numeros_invalidos:
            raise ConnectionError(f"el número de {destinatario} no existe")
        self.traza.paso(f"   [Mensaje de texto -> {destinatario}] {mensaje}")


class TrabajadorNotificaciones:
    """Saca avisos de la cola. Confirma cada mensaje solo después de enviarlo o de pasarlo a la DLQ."""

    def __init__(self, cola: ColaEnMemoria, notificadores: dict[str, Notificador], traza: Trazador):
        self.cola = cola
        self.notificadores = notificadores
        self.traza = traza

    def procesar(self) -> None:
        maximo = ConfiguracionReglas().intentos_notificacion
        for _ in range(self.cola.pendientes("notificaciones")):
            msg = self.cola.recibir("notificaciones")
            aviso = Aviso(msg["id"], msg["destinatario"], msg["sede"], msg["mensaje"], msg.get("intentos", 0))
            try:
                self.notificadores[aviso.sede].enviar(aviso.destinatario, aviso.contenido)
                aviso.registrar_intento(True, maximo)
            except ConnectionError as e:
                estado = aviso.registrar_intento(False, maximo)
                msg["intentos"] = aviso.intentos
                if estado is EstadoAviso.MUERTO:
                    self.cola.a_muertos(msg)
                    self.traza.paso(f"   [Trabajador] {aviso.id_aviso} falló {aviso.intentos} veces ({e}): pasa a la cola de mensajes muertos")
                else:
                    self.cola.devolver("notificaciones", msg)
                    self.traza.paso(f"   [Trabajador] {aviso.id_aviso} intento {aviso.intentos} falló ({e}): queda en la cola")


class TrabajadorPagos:
    """Consume la cola de resultados y se la entrega al contexto Pagos."""

    def __init__(self, cola: ColaEnMemoria, servicio_pagos):
        self.cola = cola
        self.servicio = servicio_pagos

    def procesar(self) -> None:
        while True:
            msg = self.cola.recibir("pagos")
            if msg is None:
                return
            self.servicio.procesar_resultado(msg)


class PasarelaPagosSimulada(PasarelaPagos):
    """Pasarela idempotente por clave: la misma clave nunca genera un segundo cargo."""

    def __init__(self):
        self._por_clave: dict[str, str] = {}
        self.cargos: list[tuple[str, str, str]] = []
        self.reembolsos: list[tuple[str, str]] = []
        self.tarjetas_rechazadas: set[str] = set()

    def cobrar(self, clave_idempotencia, pagador, monto):
        if clave_idempotencia in self._por_clave:
            return self._por_clave[clave_idempotencia]
        if pagador in self.tarjetas_rechazadas:
            raise ValueError("tarjeta rechazada")
        id_cargo = f"CARGO-{len(self.cargos) + 1:03d}"
        self.cargos.append((id_cargo, pagador, str(monto)))
        self._por_clave[clave_idempotencia] = id_cargo
        return id_cargo

    def reembolsar(self, clave_idempotencia, id_cargo, monto):
        if clave_idempotencia in self._por_clave:
            return self._por_clave[clave_idempotencia]
        id_reembolso = f"REEMB-{len(self.reembolsos) + 1:03d}"
        self.reembolsos.append((id_reembolso, id_cargo))
        self._por_clave[clave_idempotencia] = id_reembolso
        return id_reembolso

    def cargos_de(self, pagador: str) -> int:
        return sum(1 for _, p, _ in self.cargos if p == pagador)
