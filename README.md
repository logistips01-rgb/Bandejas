# Dashboard de Aprovisionamiento — Bandejas

Dashboard web de aprovisionamiento **sin servidor en producción**.

- **`watcher.py`** corre en tu máquina local: vigila la carpeta donde el ERP
  deja los Excel, los procesa con pandas y publica el resultado en
  **Firebase Firestore** (colección `dashboard_aprov`).
- **`index.html`** se publica en **GitHub Pages** y lee de Firestore con el
  SDK de JavaScript. Acceso restringido con **Firebase Auth** (email/password).

```
ERP ──► carpeta vigilada ──► watcher.py (pandas) ──► Firestore ──► index.html (GitHub Pages)
```

## Estructura del repo

```
.
├── index.html                 # Dashboard (GitHub Pages)
├── assets/
│   ├── app.js                 # Lógica de cliente (auth + render + Firestore)
│   └── firebase-config.js     # Config web de Firebase (editar con tus valores)
├── firestore.rules            # Reglas de seguridad (lectura solo para ti)
├── watcher/
│   ├── watcher.py             # Procesa los Excel y escribe en Firestore
│   ├── requirements.txt
│   ├── config.example.json    # Copiar a config.json y editar
│   └── serviceAccountKey.json # (NO se sube) credencial admin de Firebase
└── README.md
```

## Puesta en marcha

### 1. Firebase

1. Usa tu proyecto existente (mismo de otros proyectos).
2. **Authentication** → habilita *Email/Password* y crea tu usuario.
3. **Firestore** → crea la base de datos si no existe.
4. Despliega las reglas: `firebase deploy --only firestore:rules`.
5. Descarga la **cuenta de servicio**: Configuración del proyecto → Cuentas de
   servicio → *Generar nueva clave privada* → guárdala como
   `watcher/serviceAccountKey.json`.

### 2. Watcher (máquina local)

```bash
cd watcher
python -m venv .venv && . .venv/bin/activate   # opcional
pip install -r requirements.txt
cp config.example.json config.json             # edita watch_folder
python watcher.py            # vigilancia continua
python watcher.py --once     # un solo ciclo (pruebas)
```

### 3. Dashboard (GitHub Pages)

1. Edita `assets/firebase-config.js` con la config web de tu proyecto.
2. En GitHub: *Settings → Pages → Deploy from branch* (rama `main`, carpeta `/`).
3. Entra con tu email/contraseña.

## Lógica de cálculo

Por cada referencia **activa** del `Maestro.xlsx` (se ignoran las `BAJA`):

- **CDM** = consumo medio diario en palets = (consumo en unidades de los últimos
  30 días, solo laborables y solo salas ÷ días laborables) ÷ `Unidades_Palet`.
- **Stock operativo** = stock Merca si `Situacion == MERCA`, si no stock interno
  (en palets).
- **Multiplicador** = `1.5` si `CDM < 5`, `1.0` si `CDM ≥ 5`.
- **Disponible** = stock operativo + tránsito.
- **Pedido** = `⌈ SS + mult × CDM × Lead_time − disponible + Incremento ⌉` (mín. 0).
- **Alerta**: 🔴 si `stock_op < SS` o `días_cobertura < Lead_time`; 🟡 si
  `pedido > 0`; ✅ en otro caso.

## Ficheros Excel de entrada

| Fichero | Uso | Columnas |
|---|---|---|
| `InformeExportado.xlsx` | Stock actual | `Ubicacion`, `Referencia`, `Cantidad` |
| `Maestro.xlsx` | Config referencias | `Referencia`, `Lead_time`, `Stock_Seguridad`, `Unidades_Palet`, `Incremento`, `Situacion` |
| `PC26_*_BC_*.xlsx` | Tránsito (se suman todos) | `COD`, `Cantidad`, `RECEPCION` |
| `movimientos*.xlsx` | Consumos históricos | `Fecha`, `Origen`, `Destino`, `Referencia`, `Cantidad` |
| `Aprovisionamiento_Demanda_*.xlsx` | Descripción/previsión | `Código`, `Descripción`, `Apro` |

**Ubicaciones de stock** (resto se ignora): interno `AL6`, `AL6 SGA`, `AL6SGA`;
Merca `ARENTO`, `CAMARA BANDEJAS F19`; TXT `TXT`; Avitrans `AVITRANS`.

**Destinos sala** (movimientos): `SALA SE1`, `SALA SE1 MERCA`, `SALA SM1`,
`SALA 19 ESPECIAS`, `SP5 - TOPPING/LATAS/ASADOS`, `SP7 - LASAÑA Y CANELON`,
`SP8 - ROLLITO/VEGANA/GYOZA`.

## Seguridad

- La config web de Firebase **no es secreta** (va en el cliente). La protección
  real son Firebase Auth + las reglas de `firestore.rules`.
- `serviceAccountKey.json` y `config.json` **nunca** se suben (ver `.gitignore`).
