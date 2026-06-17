// Dashboard de aprovisionamiento — lógica de cliente.
// Lee de Firestore (colección dashboard_aprov) en tiempo real y pinta la tabla.
// Acceso protegido con Firebase Auth (email/password).

import { initializeApp } from "https://www.gstatic.com/firebasejs/10.12.2/firebase-app.js";
import {
  getAuth, signInWithEmailAndPassword, signOut, onAuthStateChanged,
} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-auth.js";
import {
  getFirestore, collection, onSnapshot,
} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-firestore.js";

import { firebaseConfig, COLECCION } from "./firebase-config.js";

// --- Inicialización ---------------------------------------------------------
const app = initializeApp(firebaseConfig);
const auth = getAuth(app);
const db = getFirestore(app);

// --- Referencias al DOM -----------------------------------------------------
const $ = (id) => document.getElementById(id);
const loginView = $("login-view");
const appView = $("app-view");
const loadingView = $("loading-view");

let datos = [];          // todas las filas (sin _meta)
let unsubscribe = null;  // listener de Firestore activo

// --- Auth -------------------------------------------------------------------
$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = $("login-error");
  err.classList.add("hidden");
  try {
    await signInWithEmailAndPassword(auth, $("email").value, $("password").value);
  } catch (ex) {
    err.textContent = "Credenciales incorrectas o acceso no autorizado.";
    err.classList.remove("hidden");
  }
});

$("logout-btn").addEventListener("click", () => signOut(auth));

onAuthStateChanged(auth, (user) => {
  loadingView.classList.add("hidden");
  if (user) {
    loginView.classList.add("hidden");
    appView.classList.remove("hidden");
    suscribe();
  } else {
    appView.classList.add("hidden");
    loginView.classList.remove("hidden");
    if (unsubscribe) { unsubscribe(); unsubscribe = null; }
  }
});

// --- Suscripción a Firestore ------------------------------------------------
function suscribe() {
  if (unsubscribe) unsubscribe();
  unsubscribe = onSnapshot(collection(db, COLECCION), (snap) => {
    datos = [];
    let meta = null;
    snap.forEach((doc) => {
      if (doc.id === "_meta") meta = doc.data();
      else datos.push(doc.data());
    });
    actualizaMeta(meta);
    render();
  }, (error) => {
    console.error("Error leyendo Firestore:", error);
    $("last-update").textContent = "Error al cargar los datos.";
  });
}

function actualizaMeta(meta) {
  if (meta?.updatedAt) {
    const fecha = meta.updatedAt.toDate ? meta.updatedAt.toDate() : new Date(meta.updatedAt);
    $("last-update").textContent = "Última actualización: " +
      fecha.toLocaleString("es-ES", { dateStyle: "medium", timeStyle: "short" });
  }
  $("kpi-total").textContent = meta?.totalRefs ?? datos.length;
  $("kpi-rojas").textContent = meta?.rojas ?? datos.filter((d) => d.alerta === "roja").length;
  $("kpi-amarillas").textContent = meta?.amarillas ?? datos.filter((d) => d.alerta === "amarilla").length;
  $("kpi-ok").textContent = meta?.ok ?? datos.filter((d) => d.alerta === "ok").length;
}

// --- Render de la tabla -----------------------------------------------------
const BADGES = {
  roja: { emoji: "🔴", txt: "Urgente", cls: "bg-red-100 text-red-700" },
  amarilla: { emoji: "🟡", txt: "A pedir", cls: "bg-amber-100 text-amber-700" },
  ok: { emoji: "✅", txt: "OK", cls: "bg-emerald-100 text-emerald-700" },
};

const num = (v, d = 2) => (v == null ? "–" : Number(v).toLocaleString("es-ES", {
  minimumFractionDigits: 0, maximumFractionDigits: d,
}));

function render() {
  const q = $("search").value.trim().toLowerCase();
  const fa = $("filter-alerta").value;

  const filas = datos.filter((d) => {
    if (fa && d.alerta !== fa) return false;
    if (q) {
      const txt = `${d.referencia} ${d.descripcion ?? ""}`.toLowerCase();
      if (!txt.includes(q)) return false;
    }
    return true;
  });

  const body = $("table-body");
  body.innerHTML = filas.map((d) => {
    const b = BADGES[d.alerta] ?? BADGES.ok;
    const pedidoCls = d.pedido > 0 ? "font-bold text-slate-900" : "text-slate-400";
    return `
      <tr class="hover:bg-slate-50">
        <td class="px-4 py-2.5">
          <span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium ${b.cls}">
            ${b.emoji} ${b.txt}
          </span>
        </td>
        <td class="px-4 py-2.5 font-mono text-slate-900">${d.referencia}</td>
        <td class="px-4 py-2.5 text-slate-600">${d.descripcion ?? ""}</td>
        <td class="px-4 py-2.5 text-right">${num(d.stock_palets)}</td>
        <td class="px-4 py-2.5 text-right">${num(d.ss)}</td>
        <td class="px-4 py-2.5 text-right">${num(d.cdm)}</td>
        <td class="px-4 py-2.5 text-right">${num(d.transito)}</td>
        <td class="px-4 py-2.5 text-right ${pedidoCls}">${num(d.pedido, 0)}</td>
      </tr>`;
  }).join("");

  $("empty-msg").classList.toggle("hidden", filas.length > 0);
}

$("search").addEventListener("input", render);
$("filter-alerta").addEventListener("change", render);
