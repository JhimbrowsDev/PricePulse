"use strict";

const UMBRAL_REPOSO_MS = 3000;
const ESPERA_MAXIMA_MS = 90000; // margen para el arranque en frío de Render
const PAUSA_REINTENTO_MS = 3000;
const INTERVALO_SALUD_MS = 60000;
const POR_PAGINA = 10;
const MAX_BYTES_CSV = 10 * 1024 * 1024; // mismo tope que la API

const $ = (id) => document.getElementById(id);
const numero = new Intl.NumberFormat("es-ES");
const precio = new Intl.NumberFormat("es-ES", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fechaHora = new Intl.DateTimeFormat("es-ES", { dateStyle: "medium", timeStyle: "short" });
// Las fechas sin hora se interpretan en UTC: se formatean en UTC para no restar un día.
const soloFecha = new Intl.DateTimeFormat("es-ES", { dateStyle: "medium", timeZone: "UTC" });

const MOTIVOS = {
  subida_brusca: "Subida brusca",
  bajada_brusca: "Bajada brusca",
  precio_nulo: "Sin precio",
  precio_no_numerico: "Precio no numérico",
  precio_no_positivo: "Precio no positivo",
};
const BRUSCAS = new Set(["subida_brusca", "bajada_brusca"]);

/** Crea un elemento; el texto va siempre por textContent porque los datos vienen de CSVs ajenos. */
function crear(etiqueta, clases = "", texto) {
  const nodo = document.createElement(etiqueta);
  nodo.className = clases;
  if (texto !== undefined) nodo.textContent = texto;
  return nodo;
}

/* ---------- Cliente HTTP y aviso de reposo ---------- */

let peticionesLentas = 0;
let despertando = false;

function pintarBanner() {
  $("banner-reposo").hidden = !despertando && peticionesLentas === 0;
}

async function pedir(ruta, { avisarSiTarda = true, timeout = ESPERA_MAXIMA_MS, signal, ...opciones } = {}) {
  let lenta = false;
  const aviso = avisarSiTarda && setTimeout(() => {
    lenta = true;
    peticionesLentas += 1;
    pintarBanner();
  }, UMBRAL_REPOSO_MS);
  const limite = AbortSignal.timeout(timeout);
  try {
    const respuesta = await fetch(API_BASE_URL + ruta, {
      ...opciones,
      signal: signal ? AbortSignal.any([signal, limite]) : limite,
    });
    const cuerpo = await respuesta.json().catch(() => null);
    if (!respuesta.ok || cuerpo === null) {
      const detalle = cuerpo?.detail;
      const error = new Error(
        typeof detalle === "string" ? detalle
          : detalle?.[0]?.msg ?? `La API respondió con el código ${respuesta.status}`,
      );
      error.status = respuesta.status;
      error.cuerpo = cuerpo;
      throw error;
    }
    return cuerpo;
  } catch (error) {
    if (error.name === "TimeoutError") throw new Error("La API tardó demasiado en responder");
    if (error instanceof TypeError) throw new Error("No se pudo conectar con la API");
    throw error;
  } finally {
    clearTimeout(aviso);
    if (lenta) peticionesLentas -= 1;
    pintarBanner();
  }
}

/* ---------- Estado de la API ---------- */

function pintarEstado(color, texto) {
  $("estado-punto").className = `size-2 rounded-full ${color}`;
  $("estado-texto").textContent = texto;
}

/** Devuelve true si la API contestó, aunque sea para decir que no tiene base de datos. */
async function comprobarSalud(opciones) {
  try {
    const salud = await pedir("/health", opciones);
    pintarEstado("bg-emerald-400", `API operativa · ${Math.round(salud.latencia_ms)} ms`);
    return true;
  } catch (error) {
    // Solo cuenta como respuesta propia la de la API: el proxy de Render también emite 502 y 503.
    if (error.cuerpo?.base_de_datos) {
      pintarEstado("bg-amber-400", "API activa, sin base de datos");
      return true;
    }
    if (conectando) pintarEstado("bg-slate-500 animate-pulse", "Conectando…");
    else pintarEstado("bg-rose-400", "API sin conexión");
    return false;
  }
}

let conectando = false;

/** Insiste hasta que la API responda y entonces carga los datos. */
async function conectar() {
  if (conectando) return;
  conectando = true;
  $("banner-error").hidden = true;
  pintarEstado("bg-slate-500 animate-pulse", "Conectando…");

  const inicio = Date.now();
  const aviso = setTimeout(() => {
    despertando = true;
    pintarBanner();
  }, UMBRAL_REPOSO_MS);

  let conectado = false;
  while (!conectado && Date.now() - inicio < ESPERA_MAXIMA_MS) {
    conectado = await comprobarSalud({ avisarSiTarda: false, timeout: 35000 });
    if (!conectado) await new Promise((listo) => setTimeout(listo, PAUSA_REINTENTO_MS));
  }

  clearTimeout(aviso);
  despertando = false;
  conectando = false;
  pintarBanner();

  if (conectado) {
    cargarAnomalias();
    buscar();
  } else {
    $("banner-error-texto").textContent = `No se pudo conectar con la API en ${API_BASE_URL}.`;
    $("banner-error").hidden = false;
    pintarEstado("bg-rose-400", "API sin conexión");
  }
}

/* ---------- Resumen y anomalías ---------- */

let productosConAnomalias = [];
let totalConAnomalias = 0;
let turnoAnomalias = 0;

function pintarResumen(resumen) {
  $("kpi-productos").textContent = numero.format(resumen.total_productos);
  $("kpi-anomalias").textContent = numero.format(resumen.total_anomalias);
  $("kpi-anomalias-detalle").textContent =
    `En ${numero.format(resumen.productos_con_anomalias)} productos`;

  const etl = resumen.ultima_ejecucion;
  if (!etl) {
    $("kpi-etl").textContent = "Sin ejecuciones";
    $("kpi-etl-detalle").textContent = "Sube un CSV para empezar";
    return;
  }
  const estados = { ok: "✓ Correcta", error: "✕ Con error", en_curso: "… En curso" };
  $("kpi-etl").textContent = fechaHora.format(new Date(etl.iniciado_en));
  $("kpi-etl-detalle").textContent = [
    estados[etl.estado] ?? etl.estado,
    etl.archivo,
    etl.filas_leidas === null ? null : `${numero.format(etl.filas_leidas)} filas`,
  ].filter(Boolean).join(" · ");
}

function filaAnomalia(anomalia) {
  const brusca = BRUSCAS.has(anomalia.motivo);
  const color = !brusca ? "text-slate-300"
    : anomalia.motivo === "subida_brusca" ? "text-rose-300" : "text-amber-300";
  const fila = crear("li", "flex items-baseline justify-between gap-3 py-2");

  const izquierda = crear("div");
  izquierda.append(
    crear("span", `font-medium ${color}`, MOTIVOS[anomalia.motivo] ?? anomalia.motivo),
    crear("span", "block text-xs text-slate-500", soloFecha.format(new Date(anomalia.fecha))),
  );

  const derecha = crear("div", "text-right tabular-nums");
  derecha.append(
    crear("span", "block", anomalia.precio === null
      ? `«${anomalia.precio_original ?? "vacío"}»`
      : precio.format(anomalia.precio)),
  );
  if (anomalia.variacion_pct !== null) {
    const flecha = anomalia.variacion_pct > 0 ? "▲ +" : "▼ ";
    derecha.append(crear("span", `block text-xs ${color}`, `${flecha}${precio.format(anomalia.variacion_pct)} %`));
  }
  fila.append(izquierda, derecha);
  return fila;
}

function pintarAnomalias() {
  const soloBruscas = $("solo-bruscas").checked;
  const tarjetas = [];
  for (const producto of productosConAnomalias) {
    const anomalias = producto.anomalias.filter((a) => !soloBruscas || BRUSCAS.has(a.motivo));
    if (!anomalias.length) continue;

    const tarjeta = crear("li", "rounded-xl border border-slate-800 bg-slate-900 p-4 text-sm");
    const actual = producto.precio_actual === null
      ? "Sin precio válido"
      : `Precio vigente: ${precio.format(producto.precio_actual)}`;
    const lista = crear("ul", "mt-2 divide-y divide-slate-800 border-t border-slate-800");
    lista.append(...anomalias.map(filaAnomalia));
    tarjeta.append(
      crear("h3", "font-semibold", producto.nombre),
      crear("p", "text-xs text-slate-500", `${producto.sku} · ${actual}`),
      lista,
    );
    tarjetas.push(tarjeta);
  }
  $("anomalias").replaceChildren(...tarjetas);
  $("anomalias-estado").textContent = tarjetas.length
    ? ""
    : soloBruscas ? "No hay variaciones bruscas en los productos cargados." : "No hay anomalías registradas.";
  $("mas-anomalias").hidden = productosConAnomalias.length >= totalConAnomalias;
}

async function cargarAnomalias({ anadir = false } = {}) {
  const turno = ++turnoAnomalias;
  const offset = anadir ? productosConAnomalias.length : 0;
  $("mas-anomalias").disabled = true;
  if (!anadir) $("anomalias-estado").textContent = "Cargando anomalías…";
  try {
    const datos = await pedir(`/api/v1/analytics/anomalias?limit=100&offset=${offset}`);
    if (turno !== turnoAnomalias) return;
    productosConAnomalias = anadir ? productosConAnomalias.concat(datos.productos) : datos.productos;
    totalConAnomalias = datos.resumen.productos_con_anomalias;
    pintarResumen(datos.resumen);
    pintarAnomalias();
  } catch (error) {
    if (turno === turnoAnomalias) $("anomalias-estado").textContent = error.message;
  } finally {
    $("mas-anomalias").disabled = false;
  }
}

/* ---------- Buscador ---------- */

let desplazamiento = 0;
let busquedaEnCurso;

function filaProducto(producto) {
  const fila = crear("tr", "align-top hover:bg-slate-900");

  const nombre = crear("td", "px-4 py-3");
  nombre.append(
    crear("span", "block font-medium", producto.nombre),
    crear("span", "block text-xs text-slate-500", producto.sku),
  );
  if (producto.descripcion) {
    nombre.append(crear("span", "mt-1 block max-w-md text-xs text-slate-400", producto.descripcion));
  }

  fila.append(
    nombre,
    crear("td", "hidden px-4 py-3 sm:table-cell", producto.marca ?? "—"),
    crear("td", "hidden px-4 py-3 capitalize sm:table-cell", producto.categoria ?? "—"),
    crear("td", "px-4 py-3 text-right tabular-nums",
      producto.precio_actual === null ? "Sin precio válido" : precio.format(producto.precio_actual)),
  );
  return fila;
}

async function buscar(offset = 0) {
  busquedaEnCurso?.abort(); // una respuesta antigua no debe pisar a la nueva
  busquedaEnCurso = new AbortController();
  const { signal } = busquedaEnCurso;

  const parametros = new URLSearchParams({ limit: POR_PAGINA, offset });
  for (const [clave, valor] of new FormData($("form-buscar"))) {
    if (valor.trim()) parametros.set(clave, valor.trim());
  }
  const vaciar = (mensaje) => {
    $("resultados").replaceChildren();
    $("buscar-estado").textContent = mensaje;
    $("anterior").disabled = $("siguiente").disabled = true;
  };
  const minimo = parametros.get("precio_min");
  const maximo = parametros.get("precio_max");
  if (minimo && maximo && Number(minimo) > Number(maximo)) {
    vaciar("El precio mínimo no puede ser mayor que el máximo.");
    return;
  }

  $("buscar-estado").textContent = "Buscando…";
  try {
    const datos = await pedir(`/api/v1/productos/buscar?${parametros}`, { signal });
    if (signal.aborted) return;
    desplazamiento = offset;
    $("resultados").replaceChildren(...datos.items.map(filaProducto));
    $("buscar-estado").textContent = datos.items.length
      ? `${offset + 1}–${offset + datos.items.length} de ${numero.format(datos.total)} productos`
      : "Ningún producto coincide con la búsqueda.";
    $("anterior").disabled = offset === 0;
    $("siguiente").disabled = offset + datos.items.length >= datos.total;
  } catch (error) {
    if (!signal.aborted) vaciar(error.message);
  }
}

/* ---------- Subida de CSV ---------- */

const CAMPOS_RESUMEN = {
  filas_procesadas: "Filas procesadas",
  filas_insertadas: "Filas insertadas",
  anomalias_detectadas: "Anomalías",
  filas_rechazadas: "Rechazadas",
  filas_duplicadas: "Duplicadas",
  historial_cambiado: "Historial cambiado",
};

async function subir(evento) {
  evento.preventDefault();
  const formulario = evento.target;
  const archivo = formulario.elements.file.files[0];
  const estado = $("subida-estado");
  $("subida-resumen").hidden = true;

  if (!archivo.name.toLowerCase().endsWith(".csv")) {
    estado.textContent = "El archivo debe tener extensión .csv.";
    return;
  }
  if (archivo.size > MAX_BYTES_CSV) {
    estado.textContent = "El CSV supera los 10 MB.";
    return;
  }

  $("subir").disabled = true;
  estado.textContent = `Procesando ${archivo.name}…`;
  try {
    // Sin aviso de reposo: una ingesta lenta no significa que el servidor esté dormido.
    const resumen = await pedir("/api/v1/ingest", {
      method: "POST",
      headers: { "X-API-Key": $("clave").value },
      body: new FormData(formulario),
      avisarSiTarda: false,
      timeout: 180000,
    });
    $("subida-resumen").replaceChildren(...Object.entries(CAMPOS_RESUMEN).map(([clave, titulo]) => {
      const celda = crear("div", "rounded-lg border border-slate-800 bg-slate-950 p-3");
      celda.append(
        crear("dt", "text-xs text-slate-400", titulo),
        crear("dd", "mt-1 text-xl font-semibold", numero.format(resumen[clave])),
      );
      return celda;
    }));
    $("subida-resumen").hidden = false;
    estado.textContent = `✓ ${resumen.archivo} procesado correctamente.`;
    formulario.elements.file.value = ""; // la clave se conserva para la siguiente subida
  } catch (error) {
    estado.textContent = `✕ ${error.message}`;
  } finally {
    $("subir").disabled = false;
    // También tras un fallo: la ejecución con error queda registrada.
    cargarAnomalias();
    buscar();
  }
}

/* ---------- Eventos e inicio ---------- */

let temporizadorBusqueda;
$("form-buscar").addEventListener("input", () => {
  clearTimeout(temporizadorBusqueda);
  temporizadorBusqueda = setTimeout(buscar, 350);
});
$("form-buscar").addEventListener("submit", (evento) => {
  evento.preventDefault();
  clearTimeout(temporizadorBusqueda);
  buscar();
});
$("anterior").addEventListener("click", () => buscar(Math.max(0, desplazamiento - POR_PAGINA)));
$("siguiente").addEventListener("click", () => buscar(desplazamiento + POR_PAGINA));
$("solo-bruscas").addEventListener("change", pintarAnomalias);
$("mas-anomalias").addEventListener("click", () => cargarAnomalias({ anadir: true }));
$("form-subida").addEventListener("submit", subir);
$("reintentar").addEventListener("click", conectar);

// El indicador solo se refresca con la pestaña visible, para no mantener despierto el servidor sin motivo.
setInterval(() => {
  if (!document.hidden && !conectando) comprobarSalud({ timeout: 35000 });
}, INTERVALO_SALUD_MS);

conectar();
