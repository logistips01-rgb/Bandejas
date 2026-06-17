#!/usr/bin/env python3
"""
watcher.py — Vigila la carpeta donde el ERP deposita los Excel de aprovisionamiento,
los procesa con pandas y publica el resultado en Firebase Firestore.

Diseñado para correr en una máquina local (no necesita servidor en producción).
El dashboard (index.html en GitHub Pages) lee directamente de Firestore.

Uso:
    python watcher.py            # modo vigilancia continua (watchdog)
    python watcher.py --once     # procesa una vez y termina (útil para pruebas/cron)

Configuración en watcher/config.json (ver config.example.json).
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from glob import glob
from pathlib import Path

import pandas as pd

# ---------------------------------------------------------------------------
# Constantes de negocio
# ---------------------------------------------------------------------------

# Ubicaciones de stock en InformeExportado.xlsx (columna "Ubicacion")
UBICACIONES_INTERNO = {"AL6", "AL6 SGA", "AL6SGA"}
UBICACIONES_MERCA = {"ARENTO", "CAMARA BANDEJAS F19"}
UBICACIONES_TXT = {"TXT"}
UBICACIONES_AVITRANS = {"AVITRANS"}
UBICACIONES_VALIDAS = (
    UBICACIONES_INTERNO | UBICACIONES_MERCA | UBICACIONES_TXT | UBICACIONES_AVITRANS
)

# Destinos de tipo sala / línea de producción en movimientos*.xlsx (columna "Destino")
DESTINOS_SALA = {
    "SALA SE1",
    "SALA SE1 MERCA",
    "SALA SM1",
    "SALA 19 ESPECIAS",
    "SP5 - TOPPING/LATAS/ASADOS",
    "SP7 - LASAÑA Y CANELON",
    "SP8 - ROLLITO/VEGANA/GYOZA",
}

# Ventana de consumo
DIAS_VENTANA_CONSUMO = 30

# Umbral del multiplicador de seguridad sobre el consumo
CDM_UMBRAL_MULT = 5.0
MULT_BAJO = 1.5   # CDM < 5
MULT_ALTO = 1.0   # CDM >= 5

# Estado de alerta
ALERTA_ROJA = "roja"
ALERTA_AMARILLA = "amarilla"
ALERTA_OK = "ok"

log = logging.getLogger("watcher")


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def normaliza_texto(valor) -> str:
    """Normaliza un texto: quita espacios sobrantes y pasa a mayúsculas.

    No quita acentos porque algunos destinos los usan (p.ej. "SP7 - LASAÑA...").
    """
    if valor is None or (isinstance(valor, float) and math.isnan(valor)):
        return ""
    return " ".join(str(valor).strip().upper().split())


def normaliza_ref(valor) -> str:
    """Normaliza una referencia para cruzar entre ficheros."""
    if valor is None or (isinstance(valor, float) and math.isnan(valor)):
        return ""
    return str(valor).strip().upper()


def busca_columna(df: pd.DataFrame, *candidatas: str) -> str | None:
    """Devuelve el nombre real de la primera columna que coincida (ignorando
    mayúsculas/acentos/espacios) con alguna de las candidatas."""
    def clave(s: str) -> str:
        s = unicodedata.normalize("NFKD", str(s))
        s = "".join(c for c in s if not unicodedata.combining(c))
        return s.strip().lower().replace(" ", "").replace("_", "")

    mapa = {clave(c): c for c in df.columns}
    for cand in candidatas:
        real = mapa.get(clave(cand))
        if real is not None:
            return real
    return None


def a_numero(serie: pd.Series) -> pd.Series:
    """Convierte una serie a numérico tolerando comas decimales y vacíos."""
    s = serie.astype(str).str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    # Si el original ya era numérico, el replace anterior puede romperlo; probamos directo primero.
    directo = pd.to_numeric(serie, errors="coerce")
    alterno = pd.to_numeric(s, errors="coerce")
    return directo.where(directo.notna(), alterno).fillna(0.0)


# ---------------------------------------------------------------------------
# Lectura de cada Excel
# ---------------------------------------------------------------------------

def lee_stock(carpeta: Path) -> dict[str, dict[str, float]]:
    """InformeExportado.xlsx -> stock por referencia desglosado por tipo de almacén.

    Devuelve: {ref: {"interno": x, "merca": y, "txt": z, "avitrans": w}}
    Las cantidades están en UNIDADES (se pasan a palets más tarde).
    """
    ruta = carpeta / "InformeExportado.xlsx"
    if not ruta.exists():
        log.warning("No se encontró %s", ruta.name)
        return {}

    df = pd.read_excel(ruta)
    col_ubi = busca_columna(df, "Ubicacion", "Ubicación")
    col_ref = busca_columna(df, "Referencia", "Ref")
    col_cant = busca_columna(df, "Cantidad", "Cant")
    if not all([col_ubi, col_ref, col_cant]):
        log.error("InformeExportado.xlsx: faltan columnas (Ubicacion/Referencia/Cantidad)")
        return {}

    df["_ubi"] = df[col_ubi].map(normaliza_texto)
    df["_ref"] = df[col_ref].map(normaliza_ref)
    df["_cant"] = a_numero(df[col_cant])
    df = df[df["_ubi"].isin(UBICACIONES_VALIDAS)]

    stock: dict[str, dict[str, float]] = {}
    for _, fila in df.iterrows():
        ref = fila["_ref"]
        if not ref:
            continue
        s = stock.setdefault(ref, {"interno": 0.0, "merca": 0.0, "txt": 0.0, "avitrans": 0.0})
        ubi, cant = fila["_ubi"], fila["_cant"]
        if ubi in UBICACIONES_INTERNO:
            s["interno"] += cant
        elif ubi in UBICACIONES_MERCA:
            s["merca"] += cant
        elif ubi in UBICACIONES_TXT:
            s["txt"] += cant
        elif ubi in UBICACIONES_AVITRANS:
            s["avitrans"] += cant
    log.info("Stock: %d referencias leídas de %s", len(stock), ruta.name)
    return stock


def lee_maestro(carpeta: Path) -> dict[str, dict]:
    """Maestro.xlsx -> configuración por referencia."""
    ruta = carpeta / "Maestro.xlsx"
    if not ruta.exists():
        log.warning("No se encontró %s", ruta.name)
        return {}

    df = pd.read_excel(ruta)
    col_ref = busca_columna(df, "Referencia", "Ref")
    col_lt = busca_columna(df, "Lead_time", "Leadtime", "Lead time", "LT")
    col_ss = busca_columna(df, "Stock_Seguridad", "Stock Seguridad", "SS")
    col_up = busca_columna(df, "Unidades_Palet", "Unidades Palet", "Ud_Palet", "UnidadesPalet")
    col_inc = busca_columna(df, "Incremento", "Inc")
    col_sit = busca_columna(df, "Situacion", "Situación", "Estado")
    if not col_ref:
        log.error("Maestro.xlsx: no se encuentra la columna Referencia")
        return {}

    maestro: dict[str, dict] = {}
    for _, fila in df.iterrows():
        ref = normaliza_ref(fila[col_ref])
        if not ref:
            continue
        up = float(a_numero(pd.Series([fila[col_up]])).iloc[0]) if col_up else 1.0
        maestro[ref] = {
            "lead_time": float(a_numero(pd.Series([fila[col_lt]])).iloc[0]) if col_lt else 0.0,
            "ss": float(a_numero(pd.Series([fila[col_ss]])).iloc[0]) if col_ss else 0.0,
            "unidades_palet": up if up > 0 else 1.0,
            "incremento": float(a_numero(pd.Series([fila[col_inc]])).iloc[0]) if col_inc else 0.0,
            "situacion": normaliza_texto(fila[col_sit]) if col_sit else "ACTIVA",
        }
    log.info("Maestro: %d referencias", len(maestro))
    return maestro


def lee_transito(carpeta: Path) -> dict[str, float]:
    """PC26_*_BC_*.xlsx -> tránsito (en unidades) sumando TODOS los ficheros."""
    rutas = sorted(carpeta.glob("PC26_*_BC_*.xlsx"))
    if not rutas:
        log.warning("No se encontraron ficheros PC26_*_BC_*.xlsx")
        return {}

    transito: dict[str, float] = {}
    for ruta in rutas:
        df = pd.read_excel(ruta)
        col_cod = busca_columna(df, "COD", "Codigo", "Código", "Referencia")
        col_cant = busca_columna(df, "Cantidad", "Cant")
        if not all([col_cod, col_cant]):
            log.error("%s: faltan columnas COD/Cantidad", ruta.name)
            continue
        df["_cod"] = df[col_cod].map(normaliza_ref)
        df["_cant"] = a_numero(df[col_cant])
        for ref, sub in df.groupby("_cod"):
            if ref:
                transito[ref] = transito.get(ref, 0.0) + float(sub["_cant"].sum())
    log.info("Tránsito: %d referencias (de %d ficheros PC26)", len(transito), len(rutas))
    return transito


def lee_consumo(carpeta: Path) -> dict[str, float]:
    """movimientos*.xlsx -> consumo total (unidades) por referencia en la ventana.

    Filtros: últimos 30 días, lunes a viernes, destino de tipo sala.
    Devuelve consumo total en unidades (positivo). La media diaria se calcula fuera.
    """
    rutas = sorted(carpeta.glob("movimientos*.xlsx"))
    if not rutas:
        log.warning("No se encontraron ficheros movimientos*.xlsx")
        return {}

    hoy = datetime.now()
    desde = hoy - timedelta(days=DIAS_VENTANA_CONSUMO)

    consumo: dict[str, float] = {}
    for ruta in rutas:
        df = pd.read_excel(ruta)
        col_fecha = busca_columna(df, "Fecha", "Date")
        col_dest = busca_columna(df, "Destino", "Dest")
        col_ref = busca_columna(df, "Referencia", "Ref", "COD")
        col_cant = busca_columna(df, "Cantidad", "Cant")
        if not all([col_fecha, col_dest, col_ref, col_cant]):
            log.error("%s: faltan columnas (Fecha/Destino/Referencia/Cantidad)", ruta.name)
            continue

        df["_fecha"] = pd.to_datetime(df[col_fecha], errors="coerce", dayfirst=True)
        df["_dest"] = df[col_dest].map(normaliza_texto)
        df["_ref"] = df[col_ref].map(normaliza_ref)
        df["_cant"] = a_numero(df[col_cant])

        df = df[df["_fecha"].notna()]
        df = df[df["_fecha"] >= desde]                  # últimos 30 días
        df = df[df["_fecha"].dt.dayofweek < 5]          # lunes a viernes
        df = df[df["_dest"].isin(DESTINOS_SALA)]        # solo salas

        # Consumo = salidas. En el ERP las salidas vienen en negativo -> usamos valor absoluto.
        df["_consumo"] = df["_cant"].abs()
        for ref, sub in df.groupby("_ref"):
            if ref:
                consumo[ref] = consumo.get(ref, 0.0) + float(sub["_consumo"].sum())
    log.info("Consumo: %d referencias con movimientos en ventana", len(consumo))
    return consumo


def lee_demanda(carpeta: Path) -> dict[str, dict]:
    """Aprovisionamiento_Demanda_*.xlsx -> descripción y previsión por referencia."""
    rutas = sorted(carpeta.glob("Aprovisionamiento_Demanda_*.xlsx"))
    if not rutas:
        log.warning("No se encontraron ficheros Aprovisionamiento_Demanda_*.xlsx")
        return {}

    demanda: dict[str, dict] = {}
    for ruta in rutas:
        df = pd.read_excel(ruta)
        col_cod = busca_columna(df, "Codigo", "Código", "COD", "Referencia")
        col_desc = busca_columna(df, "Descripcion", "Descripción", "Desc")
        col_apro = busca_columna(df, "Apro", "Aprovisionamiento")
        if not col_cod:
            log.error("%s: no se encuentra columna Código", ruta.name)
            continue
        for _, fila in df.iterrows():
            ref = normaliza_ref(fila[col_cod])
            if not ref:
                continue
            demanda[ref] = {
                "descripcion": str(fila[col_desc]).strip() if col_desc else "",
                "apro": float(a_numero(pd.Series([fila[col_apro]])).iloc[0]) if col_apro else 0.0,
            }
    log.info("Demanda: %d referencias", len(demanda))
    return demanda


# ---------------------------------------------------------------------------
# Cálculo de aprovisionamiento
# ---------------------------------------------------------------------------

def calcula_filas(
    stock: dict, maestro: dict, transito: dict, consumo: dict, demanda: dict
) -> list[dict]:
    """Aplica la lógica de negocio y devuelve una fila por referencia activa."""
    # Días laborables dentro de la ventana de 30 días (para la media diaria).
    hoy = datetime.now().date()
    desde = hoy - timedelta(days=DIAS_VENTANA_CONSUMO)
    dias_laborables = sum(
        1 for i in range((hoy - desde).days + 1)
        if (desde + timedelta(days=i)).weekday() < 5
    )
    dias_laborables = max(dias_laborables, 1)

    filas: list[dict] = []
    for ref, cfg in maestro.items():
        situacion = cfg["situacion"]
        if situacion == "BAJA":
            continue  # las referencias de baja no se aprovisionan

        up = cfg["unidades_palet"]
        s = stock.get(ref, {"interno": 0.0, "merca": 0.0, "txt": 0.0, "avitrans": 0.0})

        # Stock operativo según situación, en palets
        stock_op_ud = s["merca"] if situacion == "MERCA" else s["interno"]
        stock_op = stock_op_ud / up

        # Consumo medio diario (palets/día)
        consumo_ud = consumo.get(ref, 0.0)
        cdm = (consumo_ud / dias_laborables) / up

        # Tránsito en palets
        transito_pal = transito.get(ref, 0.0) / up

        mult = MULT_BAJO if cdm < CDM_UMBRAL_MULT else MULT_ALTO
        disponible = stock_op + transito_pal
        ss = cfg["ss"]
        lead_time = cfg["lead_time"]
        incremento = cfg["incremento"]

        pedido_calc = ss + mult * cdm * lead_time - disponible + incremento
        pedido = max(0, math.ceil(pedido_calc))

        dias_cobertura = (stock_op / cdm) if cdm > 0 else float("inf")

        if stock_op < ss or dias_cobertura < lead_time:
            alerta = ALERTA_ROJA
        elif pedido > 0:
            alerta = ALERTA_AMARILLA
        else:
            alerta = ALERTA_OK

        info = demanda.get(ref, {})
        filas.append({
            "referencia": ref,
            "descripcion": info.get("descripcion", ""),
            "situacion": situacion,
            "stock_palets": round(stock_op, 2),
            "stock_unidades": round(stock_op_ud, 2),
            "ss": round(ss, 2),
            "cdm": round(cdm, 2),
            "transito": round(transito_pal, 2),
            "lead_time": round(lead_time, 2),
            "incremento": round(incremento, 2),
            "disponible": round(disponible, 2),
            "dias_cobertura": round(dias_cobertura, 1) if math.isfinite(dias_cobertura) else None,
            "alerta": alerta,
            "pedido": pedido,
            "apro": round(info.get("apro", 0.0), 2),
        })

    # Orden: primero rojas, luego amarillas, luego ok; dentro por pedido descendente.
    orden_alerta = {ALERTA_ROJA: 0, ALERTA_AMARILLA: 1, ALERTA_OK: 2}
    filas.sort(key=lambda f: (orden_alerta[f["alerta"]], -f["pedido"], f["referencia"]))
    return filas


# ---------------------------------------------------------------------------
# Publicación en Firestore
# ---------------------------------------------------------------------------

def publica_firestore(filas: list[dict], cfg: dict) -> None:
    """Escribe el snapshot en la colección dashboard_aprov.

    Estructura:
      dashboard_aprov/_meta            -> {updatedAt, totalRefs, rojas, amarillas, ok}
      dashboard_aprov/<referencia>     -> fila de cada referencia
    Las referencias que ya no aparecen se eliminan.
    """
    import firebase_admin
    from firebase_admin import credentials, firestore

    coleccion = cfg.get("coleccion", "dashboard_aprov")
    cred_path = cfg["service_account_path"]

    if not firebase_admin._apps:
        cred = credentials.Certificate(cred_path)
        firebase_admin.initialize_app(cred)
    db = firestore.client()
    col = db.collection(coleccion)

    # Refs presentes ahora
    refs_actuales = {f["referencia"] for f in filas}

    # Borra documentos obsoletos (refs que ya no vienen), en lotes.
    existentes = [d.id for d in col.stream() if d.id != "_meta"]
    obsoletas = [r for r in existentes if r not in refs_actuales]
    _borra_en_lotes(db, col, obsoletas)

    # Escribe/actualiza en lotes de 450 (límite de 500 ops por batch).
    ahora = datetime.now(timezone.utc)
    lote = db.batch()
    n = 0
    for fila in filas:
        doc_id = fila["referencia"].replace("/", "_")  # Firestore no admite "/" en IDs
        lote.set(col.document(doc_id), {**fila, "updatedAt": ahora})
        n += 1
        if n % 450 == 0:
            lote.commit()
            lote = db.batch()

    conteo = {
        "rojas": sum(1 for f in filas if f["alerta"] == ALERTA_ROJA),
        "amarillas": sum(1 for f in filas if f["alerta"] == ALERTA_AMARILLA),
        "ok": sum(1 for f in filas if f["alerta"] == ALERTA_OK),
    }
    lote.set(col.document("_meta"), {
        "updatedAt": ahora,
        "totalRefs": len(filas),
        **conteo,
    })
    lote.commit()
    log.info("Firestore actualizado: %d refs (%s), %d obsoletas borradas",
             len(filas), conteo, len(obsoletas))


def _borra_en_lotes(db, col, ids: list[str]) -> None:
    if not ids:
        return
    lote = db.batch()
    for i, doc_id in enumerate(ids, 1):
        lote.delete(col.document(doc_id.replace("/", "_")))
        if i % 450 == 0:
            lote.commit()
            lote = db.batch()
    lote.commit()


# ---------------------------------------------------------------------------
# Orquestación
# ---------------------------------------------------------------------------

def procesa(cfg: dict) -> None:
    carpeta = Path(cfg["watch_folder"]).expanduser()
    if not carpeta.is_dir():
        log.error("La carpeta vigilada no existe: %s", carpeta)
        return
    log.info("Procesando ficheros de %s ...", carpeta)

    stock = lee_stock(carpeta)
    maestro = lee_maestro(carpeta)
    transito = lee_transito(carpeta)
    consumo = lee_consumo(carpeta)
    demanda = lee_demanda(carpeta)

    if not maestro:
        log.error("Sin Maestro.xlsx no se puede calcular nada. Abortando este ciclo.")
        return

    filas = calcula_filas(stock, maestro, transito, consumo, demanda)
    log.info("Calculadas %d filas de aprovisionamiento", len(filas))

    try:
        publica_firestore(filas, cfg)
    except Exception:  # noqa: BLE001
        log.exception("Error publicando en Firestore")


def carga_config(ruta: Path) -> dict:
    if not ruta.exists():
        log.error("No existe %s. Copia config.example.json a config.json y edítalo.", ruta)
        sys.exit(1)
    with ruta.open(encoding="utf-8") as f:
        return json.load(f)


def vigila(cfg: dict) -> None:
    """Modo vigilancia continua con watchdog + debounce."""
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    carpeta = str(Path(cfg["watch_folder"]).expanduser())
    debounce_s = float(cfg.get("debounce_seconds", 10))

    estado = {"pendiente": False, "ultimo": 0.0}

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            if event.is_directory:
                return
            if str(event.src_path).lower().endswith((".xlsx", ".xls")):
                estado["pendiente"] = True
                estado["ultimo"] = time.time()
                log.debug("Cambio detectado: %s", event.src_path)

    obs = Observer()
    obs.schedule(Handler(), carpeta, recursive=False)
    obs.start()
    log.info("Vigilando %s (debounce %.0fs). Ctrl+C para salir.", carpeta, debounce_s)

    # Primer procesado al arrancar
    procesa(cfg)
    try:
        while True:
            time.sleep(1)
            if estado["pendiente"] and (time.time() - estado["ultimo"]) >= debounce_s:
                estado["pendiente"] = False
                procesa(cfg)
    except KeyboardInterrupt:
        log.info("Parando...")
    finally:
        obs.stop()
        obs.join()


def main() -> None:
    parser = argparse.ArgumentParser(description="Watcher de aprovisionamiento -> Firestore")
    parser.add_argument("--once", action="store_true", help="Procesa una vez y termina")
    parser.add_argument("--config", default=str(Path(__file__).parent / "config.json"))
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = carga_config(Path(args.config))
    if args.once:
        procesa(cfg)
    else:
        vigila(cfg)


if __name__ == "__main__":
    main()
