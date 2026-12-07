# README

# PSet 3: ReservaU a escala

Nombre: Juan David Aguilar

## Cómo ejecutar

Desde `implementacion/`:

```bash
docker build -t reservau-v3 .
docker run reservau-v3
```

También se puede correr con `python simulacion.py`. Solo usa la biblioteca estándar de Python.

## Estructura

```
implementacion/
├── dominio/          reglas de negocio, no importa nada externo
├── casos_de_uso/     CU-1, CU-2, CU-5, CU-6, CU-7 y los puertos
├── adaptadores/      API, balanceador, repositorios, caché, cola, notificadores y pasarela
├── simulacion.py     12 escenarios que solo envían solicitudes HTTP al balanceador
└── Dockerfile
```

Los PDF están en `entregables/`.

## Estimación

```
Solicitudes en la hora:  12,000 × (20 + 1.5) = 258,000
Minuto pico (10%):       258,000 × 0.10      = 25,800 por minuto
Por segundo:             25,800 / 60          = 430 solicitudes/s
Servidores:              430 / 500            = 1
Con uno caído (N + 1):   1 + 1                = 2 servidores
```

Con 2 servidores, si uno cae, el otro atiende 430 de sus 500 solicitudes/s. La simulación usa 3 instancias para tener margen: si una cae, quedan 1000 solicitudes/s. Así, una caída como la de las 7:12 ya no detiene ReservaU (RNF-09, escenario 10).

## Balanceo

Se eligió **round robin con health check**. Las solicitudes son cortas y similares, y las instancias no guardan estado, así que cualquiera puede atender cualquier solicitud. Antes de enviar, el balanceador revisa `/health` y salta las instancias caídas (`BalanceadorDeCarga._sana`).

Se descartó least connections, que solo aporta cuando unas solicitudes tardan mucho más que otras, y las sesiones pegajosas, que atan al estudiante a una instancia que se puede caer.

Si se cae el balanceador, se vuelve el nuevo punto único de falla. La propuesta es un par **activo-pasivo** con una IP virtual compartida: si el activo deja de responder, el pasivo toma la IP. También sirve el balanceador administrado de la nube, que ya es redundante.

## Clave de partición

Se propone **`hash(id_recurso)`**. Hay muchos recursos en cuatro sedes y el hash los reparte de forma pareja; además, cada recurso tiene pocas reservas al día, así que ninguno llena un shard.

| Consulta frecuente | Shards | Motivo |
| --- | --- | --- |
| Disponibilidad de un recurso en una fecha | Uno solo | Las reservas del recurso están juntas (RNF-15) |
| "Mis reservas" de un estudiante | Scatter-gather | Sus reservas están en recursos distintos; se mejora con un índice por estudiante |
| Reporte semanal por sede | Scatter-gather | Recorre todos los recursos; se corre en una réplica fuera del pico |

Se descartó particionar por **sede** (Campus Norte tendría mucho más que las nuevas), por **fecha** (el día de inscripciones caería en un solo shard) y por **estudiante** (la disponibilidad, que es la consulta principal, quedaría en scatter-gather).

Las dos sedes nuevas solo agregan ids que el hash reparte sin mover datos. Si el historial de 5 años exige más shards, el hashing consistente mueve solo una parte de las claves, y los años viejos se pueden archivar.

## Réplicas

| Lectura | Lee de | Motivo |
| --- | --- | --- |
| Disponibilidad | Réplica y caché | Tolera hasta 30 s de atraso (RNF-10) |
| "Mis reservas" | Réplica, salvo justo después de reservar | Ver abajo |
| Reporte semanal | Réplica | Es pesado y no debe cargar a la primaria |
| Verificación antes de reservar | Primaria | Se decide con el estado actual (RNF-11) |

Para que el estudiante vea su reserva al instante, la API guarda la versión de su última escritura y, por unos segundos, sus consultas van a la primaria o a una réplica que ya tenga esa versión.

## Caché y CDN

Se cachea el resultado de la búsqueda de disponibilidad (CU-5), con clave nodo + franja, usando **cache-aside** y un tiempo de vida de **30 segundos** (RNF-10).

Además se **invalida por evento**: con solo TTL, quien cancela seguiría viendo la franja ocupada hasta 30 s. Cuando el calendario avisa "ocupada" o "liberada", `InvalidadorCache` borra las entradas de ese recurso y el TTL queda como respaldo. En el escenario 5, 50 consultas generan solo 4 lecturas, y tras una reserva la siguiente consulta ya viene actualizada.

El **CDN** sirve la foto y el mapa de cada espacio (RNF-14): son estáticos, pesados e iguales para todos, y se entregan desde un servidor cercano sin tocar la aplicación. No van en la caché porque esta vive junto a las instancias y es para datos pequeños que cambian; las imágenes seguirían consumiendo su ancho de banda.

## Observer o cola

| Evento | Mecanismo | Motivo y qué pasa si falla |
| --- | --- | --- |
| "ocupada" / "liberada" a la caché | Observer | Es inmediato y la caché es compartida; si falla, el TTL limita el atraso a 30 s |
| "liberada" a la lista de espera | Observer | La oferta se crea en la misma operación; la lista está en la base compartida, así que cualquier instancia la procesa |
| "ocupada" a la lista de espera | Observer | Cierra la oferta antes de responder para que nadie acepte una franja ya tomada |
| Avisos al estudiante | Cola | El proveedor puede caerse; la reserva se confirma igual y el aviso se reintenta 3 veces antes de ir a mensajes muertos (RNF-07) |
| Resultado de cancelación a Pagos | Cola | Es otro contexto y Reservas no escribe en la garantía (RF-31); se confirma solo al aplicarse y los duplicados se ignoran |
| Vencimiento de oferta | Tarea programada | Depende del tiempo, no de un evento |

El calendario publica sus eventos **después de guardar**. Si hay conflicto de versión, el cambio se descarta y nadie recibe aviso.

## Contrato REST

Todas las rutas pueden responder 400 (datos inválidos), 404 (no existe) y 500 (error interno). El balanceador responde 502 si la instancia cae antes de responder y 503 si no hay instancias sanas.

| Método | Ruta | Cuerpo | Respuestas | Idempotente |
| --- | --- | --- | --- | --- |
| GET | `/health` | Ninguno | 200 | Sí |
| GET | `/v1/disponibilidad` | espacio, fecha, hora | 200 recursos libres | Sí |
| POST | `/v1/reservas` | usuario, recurso, fecha, hora | 201 reserva v1; 403 suspendido; 409 ocupada o límite diario; 422 fuera de horario | No (sin clave) |
| GET | `/v1/reservas/{id}` | Ninguno | 200 formato v1 (18:30 se lee como hora 18) | Sí |
| DELETE | `/v1/reservas/{id}` | usuario | 200 estado; 403 sin permiso; 409 no activa | No (la 2.ª vez da 409) |
| GET | `/v2/disponibilidad` | espacio, fecha, inicio, duracion_min | 200 recursos libres | Sí |
| POST | `/v2/reservas` | usuario, recurso, parte?, fecha, inicio, duracion_min + Idempotency-Key | 201 reserva v2; 403; 409 ocupada, límite o clave en proceso; 422 fuera de horario u otro cuerpo con la misma clave | Sí |
| GET | `/v2/reservas/{id}` | Ninguno | 200 formato v2 | Sí |
| DELETE | `/v2/reservas/{id}` | usuario | 200; 403; 409 | No |
| POST | `/v2/lista-espera` | usuario, recurso, parte?, fecha, inicio, duracion_min | 201 posición; 403; 422 franja libre o ya en la lista | No |
| POST | `/v2/ofertas/aceptar` | usuario, recurso, parte?, fecha, inicio, duracion_min | 201 reserva; 409 límite diario; 410 oferta no vigente | No |
| POST | `/v2/pagos` | id_reserva, usuario, monto_centavos + Idempotency-Key | 201 aprobado; 402 rechazada; 403 no es el dueño; 409 no activa o en proceso; 422 sin garantía u otro cuerpo | Sí |

**Por qué `/v2/`:** la app actual envía `"hora": 18`, que no puede expresar una sala a las 18:30 ni 90 minutos (RF-23). Cambiar ese campo rompería la app de la mitad de los estudiantes (RNF-12). Por eso `/v1/` se mantiene y `/v2/` usa `inicio` y `duracion_min`. Ambas llaman a los mismos casos de uso; solo cambia la traducción en el adaptador (escenario 9).

## Facade del PSet 2

`ReservaUFacade` coordinaba calendario, sede, no-shows y notificación. Ahora se dividió en:

- **Casos de uso:** cada operación es su propia clase (`ReservarRecurso`, `CancelarReserva`, `PagarGarantia`, `UnirseListaEspera`, `AceptarOferta`, `BuscarEspaciosDisponibles`) y habla con el exterior solo por puertos.
- **Adaptador de entrada:** el punto de entrada ahora es la API REST (`ApiReservaU`), que traduce v1 o v2 y llama al caso de uso.

La Facade dependía directamente de la memoria y de los notificadores, así que migrar a una base de datos (RNF-13) obligaba a modificarla.

## Cambio Control de version.

El candado del PSet 2 vive en la memoria de un proceso; con 3 instancias, cada una tendría el suyo y dos solicitudes simultáneas pasarían (RNF-03).

Ahora cada calendario tiene una `version` y solo se guarda si no cambió desde que se leyó (`UPDATE ... WHERE version = ?`). Si otra instancia guardó antes, `ReservarRecurso` recarga y verifica otra vez, hasta 3 veces. Como lo controla la base compartida, funciona entre instancias (escenario 12).

## Tabla de decisiones

| Decisión | Requerimiento | Alternativa descartada | Qué se rompe sin ella | Clases y métodos |
| --- | --- | --- | --- | --- |
| Hexagonal | RNF-13 (esc. 11) | Casos de uso atados a la memoria, como la Facade | Migrar la base o el proveedor de SMS obliga a tocar reglas y casos de uso | `puertos.py`; `RepositorioCalendariosMemoria`, `RepositorioCalendariosSQLite`; `construir_sistema` |
| Agregado `CalendarioRecurso` | RF-22, RF-24, RNF-03, RNF-08 (esc. 2, 3, 12) | Validar en el caso de uso y guardar reservas sueltas | Dos solicitudes ven una reserva y ambas se guardan: 3 reservas o cancha completa con una mitad ocupada | `verificar_disponibilidad`, `reservar`, `cancelar`, `obtener` (`VistaReserva` inmutable), `version` |
| Agregado `ListaEspera` | RF-25, RF-26, RF-27 (esc. 4) | Ofertas sueltas fuera de la lista | Dos ofertas pendientes a la vez, u ofertas que cambian después de terminar | `unirse`, `ofrecer_siguiente`, `verificar_aceptacion`, `registrar_ocupacion`, `vencer_oferta` |
| Agregado `Solicitante` | RF-06, RF-11, RF-12 | Contar no-shows revisando todas las reservas del mes | La suspensión requeriría consultar todos los calendarios | `registrar_no_show`, `esta_suspendido` |
| Agregado `Garantia` | RF-28 a RF-31 (esc. 7, 8) | Guardar la garantía dentro de la reserva | Reservas escribiría en los registros de Finanzas | `Garantia.aplicar_resultado`, `ServicioGarantias.cobrar`, `procesar_resultado` |
| Value objects `Franja` y `Dinero` | RF-23, RF-28 | `datetime`, `int` y `float` sueltos | Existirían franjas de 18:15 y errores de redondeo en el dinero | `Franja` y `Dinero` (`frozen`, validan al crearse) |
| Composite | RF-18 a RF-21 (esc. 1, 2) | Un `if` por tipo de nodo | Agregar alas a la biblioteca obligaría a reescribir la búsqueda | `Espacio.buscar_libres`, `EspacioCompuesto`, `Recurso.partes`, `CanchaDivisible` |
| Observer | RF-26, RNF-10 (esc. 4, 5) | Que el calendario llame directo a la lista y a la caché | El dominio dependería de un adaptador y cada nuevo interesado cambiaría el calendario | `ObservadorCalendario`, `publicar_eventos`, `GestorListaEspera`, `InvalidadorCache` |
| Caché | RNF-09, RNF-10, RNF-11 (esc. 5) | Sin caché, o solo TTL | Cada búsqueda leería todos los calendarios; con solo TTL habría hasta 30 s de datos viejos | `CacheDisponibilidadMemoria`, `invalidar_recurso`, `BuscarEspaciosDisponibles` |
| Cola | RF-16, RF-31, RNF-07 (esc. 6, 8) | Enviar el aviso dentro de la solicitud | Vuelve el incidente: proveedor caído, error, reintento y "hora ocupada" | `ColaEnMemoria`, `TrabajadorNotificaciones`, `TrabajadorPagos` |
| Idempotencia | RNF-06 (esc. 7, 10) | Claves en cada instancia, o sin claves | Triple cobro; api-3 no vería la clave de api-2 | `ApiReservaU._idempotente`, `AlmacenCompartido` |
| Versionado | RF-32, RNF-12 (esc. 9) | Cambiar el formato en la misma ruta | Deja de funcionar la app vieja | `_franja_v1`, `_franja_v2`, `_formato_v1`, `_formato_v2` |
| Balanceo | RNF-09 (esc. 10) | Un servidor más grande o sesiones pegajosas | Otra caída como la de las 7:12 | `BalanceadorDeCarga.enviar`, `_sana`, `/health` |
| Control de versión | RNF-03, RNF-08 (esc. 12) | El candado en memoria del PSet 2 | Dos solicitudes en instancias distintas se confirman | `CalendarioRecurso.version`, `RepositorioCalendariosSQLite.guardar` |
| Partición `hash(id_recurso)` | RNF-15 | Por sede, fecha o estudiante | La disponibilidad iría a varios shards o uno solo recibiría todo el tráfico | No se implementa |
| Réplicas | RNF-09, RNF-11 | Todo a primaria o todo a réplicas | Primaria saturada, o reservas confirmadas con datos atrasados | No se implementa |

## Recorrido de las reglas

### 3 no-shows y suspensión (RF-06, RF-11, RF-12)

1. `DELETE /v2/reservas/{id}` llega a `CancelarReserva`.
2. `CalendarioRecurso.cancelar` aplica la política: estudiante 2 h, capitán 24 h. Si falta menos, el resultado es `NoShow` (escenario 8, Ana).
3. `Solicitante.registrar_no_show` cuenta los no-shows del mes; al tercero lo suspende 7 días (paso 7a). Luego se guarda con `RepositorioSolicitantes.guardar`.
4. En su próxima reserva, el paso 2 detecta la suspensión, imprime 2a y la API responde 403.
5. Una anulación del administrador siempre da `AnuladaPorAdmin`, así que nunca suma no-shows (RF-10).

### 3 reservas simultáneas desde dos teléfonos (RF-24, RNF-08)

1. Llegan 3 solicitudes a la vez, cada una a una instancia distinta (escenario 12).
2. Las tres leen la versión 0 del calendario y pasan la verificación.
3. La primera guarda (versión 1); las otras dos reciben conflicto, recargan y verifican de nuevo.
4. La segunda guarda (versión 2); la tercera ve que Diego ya tiene 2 reservas y el agregado la rechaza sin modificar nada (409).
5. Diego queda con 2 reservas, nunca con 3.

## Escenarios

| Esc. | Verifica | Qué revisar |
| --- | --- | --- |
| 1 | RF-18, RF-19, RF-20 | 8, 3, 2 y 1 recursos según el nodo |
| 2 | RF-21, RF-22 | Paso 4d y `rechazo sin cambios = True` |
| 3 | RF-24 | Paso 6b y la franja de las 12:00 libre |
| 4 | RF-25, RF-26, RF-27 | Bruno recibe 410; Carla confirma sin aviso de "ya no está disponible" |
| 5 | RNF-10, RNF-11 | 4 lecturas para 50 consultas; dato actualizado tras reservar |
| 6 | RF-16, RNF-07 | Reserva confirmada con el proveedor caído; AV-002 en mensajes muertos |
| 7 | RNF-06 | Un solo cargo y 422 con otro monto |
| 8 | RF-29, RF-30, RF-31 | Pasos 12 (reembolso) y 12a (retención) desde la cola |
| 9 | RF-32, RNF-12 | Cada versión lee la reserva de la otra |
| 10 | RNF-06, RNF-09 | 502 de api-2, respuesta guardada en api-3, un solo cargo |
| 11 | RNF-13 | `Las dos salidas son idénticas: True` |
| 12 | RNF-03, RNF-08 | Una confirmada y una rechazada; Diego con 2 reservas |

## Supuestos y limitaciones

- **Reserva sin pagar:** retiene la franja. En producción tendría un plazo de pago.
- **Lista de espera sin control de versión:** con muchas uniones simultáneas necesitaría el mismo mecanismo del calendario.
- **Caída entre guardar y publicar:** la oferta no se crearía. Se resuelve guardando los eventos en la misma transacción (outbox).
- **App vieja y garantía:** `/v1/` no tiene ruta de pago; se paga desde `/v2/pagos`.
- **Reserva recurrente y bloqueos (RF-07 a RF-09, RF-13, RF-14):** siguen en `pset-02/` con Builder y Prototype. Este PSet se enfocó en los requerimientos nuevos; el calendario sí soporta bloqueos (pasos 4a y 4b).
