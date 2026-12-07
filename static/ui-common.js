/**
 * Funções partilhadas entre o painel (/) e a configuração (/configuracao).
 * A sessão fica num cookie HttpOnly desde 09/10/2026 (Leva D): o JavaScript
 * não lê o token; ele vai sozinho em cada requisição ao mesmo site.
 */
(function() {
  const currentTheme = localStorage.getItem("cert_robot_theme");
  if (currentTheme) {
    document.documentElement.setAttribute("data-theme", currentTheme);
  }
})();

// Onde o JWT morava até a Leva D. Só serve para apagar o que ficou de antes.
const KEY_STORAGE = "cert_robot_api_key";
const FONT_STORAGE = "cert_robot_data_fonte";
// Formato: {email, modulos}. Ver `initSidebarPorPapel` para o porque do e-mail.
const MENU_CACHE_STORAGE = "cg_menu_modulos";
// _v2 (06/11/2026): a escolha antiga é ignorada uma vez, para todo mundo ver
// o menu em ícones abaixo de 1600px (spec 2026-11-06-fluidez-design.md).
const SIDEBAR_COLLAPSED_STORAGE = "analise_certidigital_sidebar_collapsed_v2";

// A fonte dos dados é sempre "auto" (decisão L3, 01/10/2026): o seletor da
// Configuração valia só para o navegador do administrador, e "local" era o
// modo de antes do agente. As funções ficam para quem ainda as chama.
function getDataFonte() {
  return "auto";
}

function setDataFonte(_v) {
  try { localStorage.removeItem(FONT_STORAGE); } catch (_e) { /* sem storage */ }
}

// A cerca das páginas mora no servidor desde a Leva D (09/10/2026): sem
// sessão no cookie, ele manda ao login antes de entregar o HTML. O token que
// ficou no localStorage de antes não serve para mais nada e sai aqui.
(function apagarTokenAntigo() {
  try { localStorage.removeItem(KEY_STORAGE); } catch (_e) { /* sem storage */ }
})();

function lerCookie(nome) {
  const par = document.cookie.split("; ").find((c) => c.startsWith(nome + "="));
  return par ? decodeURIComponent(par.slice(nome.length + 1)) : "";
}

// O cookie anti-CSRF é legível (o de sessão não): presença dele = há sessão.
function temSessao() {
  return !!lerCookie("cg_csrf");
}

function getHeaders(json = false) {
  const h = {};
  if (json) h["Content-Type"] = "application/json";
  // Repete o valor do cookie anti-CSRF: o servidor recusa alteração vinda
  // pelo cookie de sessão sem ele (outro site não consegue ler o valor).
  const csrf = lerCookie("cg_csrf");
  if (csrf) h["X-CSRF-Token"] = csrf;
  return h;
}

function logout(motivo) {
  // `motivo === "sessao"`: a sessão caiu (401) e a pessoa volta para onde
  // estava depois de entrar; a tela de login mostra o aviso guardado.
  if (motivo === "sessao") {
    try {
      sessionStorage.setItem(TOAST_PENDENTE_STORAGE, JSON.stringify({ message: "Sessão encerrada. Entre novamente.", type: "warning" }));
    } catch (_e) { /* sem storage */ }
  }
  // Sair no SERVIDOR também (SECURITY_AUDIT #23): a rota incrementa a versão
  // da sessão e o token deixa de valer em qualquer lugar em que tenha sido
  // copiado. `keepalive` porque a página vai embora logo abaixo; a limpeza
  // local não espera a resposta — se a rede falhar, o navegador sai do mesmo
  // jeito, como sempre saiu.
  // O cookie de sessão sai pela resposta do servidor; se ela não chegar, a
  // tela de login abre igual e o cookie expira no prazo dele.
  if (temSessao()) {
    fetch("/api/logout", { method: "POST", headers: getHeaders(), keepalive: true }).catch(() => {});
  }
  localStorage.removeItem(KEY_STORAGE);
  localStorage.removeItem('user_role');
  localStorage.removeItem('user_email');
  localStorage.removeItem('cg_conta_cache');
  // O cache do menu descreve o que UMA pessoa alcanca. Sai junto com ela.
  localStorage.removeItem(MENU_CACHE_STORAGE);
  const next = motivo === "sessao" && !window.location.pathname.startsWith("/login")
    ? "?next=" + encodeURIComponent(window.location.pathname + window.location.search)
    : "";
  window.location.href = '/login' + next;
}

document.addEventListener('click', function(e) {
  const logoutBtn = e.target.closest('[data-action="logout"]');
  if (logoutBtn) {
    e.preventDefault();
    logout();
  }
  if (e.target.closest('[data-action="app-autenticador"]')) {
    e.preventDefault();
    abrirAppAutenticador();
  }
});

function initSidebarPorPapel() {
  // A sidebar virou partial em 15/08, mas a revelação dos itens restritos
  // ficou copiada em cada tela — e as cópias envelheceram em ritmos
  // diferentes: 8 telas só conheciam os itens de admin antigos, então um
  // admin no Início não via Dashboard nem Carteiras; eles só apareciam para
  // quem já estava NELES. A lista passou a morar num lugar só.
  //
  // Desde 20/08 esse lugar é a MATRIZ DE PERMISSÕES, e não mais um literal
  // aqui: o mesmo dado que governa as rotas monta o menu, então marcar
  // "Dashboard: Não entra" na tela de Níveis de acesso some com o item de
  // verdade. Antes disso a tela configurava o servidor e o menu continuava
  // mostrando tudo — a pessoa clicava e levava 403.
  //
  // Continua sendo CONVENIÊNCIA, e não barreira: o servidor confere de novo em
  // cada API. Esconder o menu não protege nada; protege é `require_modulo`.
  const MENU_POR_MODULO = {
    inicio: "nav-inicio",
    dashboard: "nav-dashboard",
    historico: "nav-historico",
    duplicidades: "nav-duplicidades",
    acompanhamento: "nav-acompanhamento",
    carteiras: "nav-carteiras",
    instalador: "nav-installer",
    usuarios: "nav-users",
    configuracao: "nav-config",
  };

  function aplicar(modulos) {
    for (const [modulo, id] of Object.entries(MENU_POR_MODULO)) {
      const el = document.getElementById(id);
      if (!el) continue;
      el.style.display = modulos[modulo] !== "nenhum" ? "flex" : "none";
    }
    // Auditoria não é módulo da matriz: junta abas do Instalador e de Carteiras.
    const aud = document.getElementById("nav-auditoria");
    if (aud) aud.style.display = (modulos.carteiras || "nenhum") !== "nenhum" || (modulos.instalador || "nenhum") !== "nenhum" ? "flex" : "none";
  }

  // ── 1. Cache: sincrono, sem rede ────────────────────────────────────────
  //
  // Sem isto o menu PISCA a cada navegacao, e o defeito foi introduzido em
  // 20/08 junto com a matriz: os cinco itens restritos nascem com
  // `display: none` no HTML, e ate 20/08 eram revelados por um
  // `localStorage.getItem("user_role")` — sincrono, no mesmo quadro. Ao trocar
  // isso por `fetch`, cada clique no menu passou a mostrar metade dos itens,
  // esperar uma ida a rede e so entao completar. Para o admin, que alcanca os
  // dez, o salto e maximo.
  //
  // Guardado POR PESSOA: a estacao e compartilhada neste escritorio, e um cache
  // solto faria o proximo a entrar ver por um instante o menu de quem saiu.
  // Chave errada e o mesmo que cache vazio — cai no comportamento de antes.
  let cache = null;
  try {
    const bruto = JSON.parse(localStorage.getItem(MENU_CACHE_STORAGE) || "null");
    if (bruto && bruto.email && bruto.email === localStorage.getItem("user_email")) {
      cache = bruto.modulos;
    }
  } catch (_e) {
    // JSON corrompido: segue sem cache, que e o caminho lento e correto.
  }
  if (cache) aplicar(cache);

  // ── 2. Rede: confirma ou corrige ────────────────────────────────────────
  //
  // Roda sempre, inclusive com cache aplicado. Permissao revogada continua
  // aparecendo no menu ate esta resposta chegar — e isso e aceitavel pelo que
  // ja estava escrito acima: o menu e conveniencia, `require_modulo` e a
  // barreira. Um item obsoleto por 200ms leva a um 403, nao a um acesso.
  fetch("/api/permissoes/minhas", { headers: getHeaders() })
    .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.status))))
    .then((dados) => {
      const modulos = dados.modulos || {};
      aplicar(modulos);
      try {
        localStorage.setItem(
          MENU_CACHE_STORAGE,
          JSON.stringify({ email: localStorage.getItem("user_email"), modulos })
        );
      } catch (_e) {
        // Cota cheia ou modo privado: o menu funciona igual, so volta a piscar.
      }
    })
    .catch(() => {
      // Falha de rede ou 503: NÃO mexe em nada. Com cache, o menu fica no
      // ultimo estado conhecido daquela pessoa; sem cache, fica como o HTML o
      // entregou — restritos escondidos, abertos visiveis. Nos dois casos
      // degrada para algo que ja foi verdade, e nunca para um menu vazio, que
      // pareceria perda de acesso.
    });
}

async function mensagemCorpoErro(r) {
  const raw = await r.text();
  try {
    const j = JSON.parse(raw);
    if (j.detail !== undefined) {
      if (Array.isArray(j.detail)) {
        return j.detail.map((x) => (x.msg != null ? x.msg : String(x))).join("; ");
      }
      return String(j.detail);
    }
    return raw.slice(0, 500);
  } catch (_e) {
    return raw.slice(0, 500);
  }
}

// O detalhe de postura (banco, chave, cofre) saiu do /api/health público
// (achado #48) e mora em /api/health/detalhado, que exige admin — a tela de
// Configuração, única consumidora, já é de admin.
async function health() {
  const r = await fetch("/api/health/detalhado", { headers: getHeaders() });
  if (!r.ok) return { ok: false };
  return r.json();
}

function applySidebarState() {
  if (window.innerWidth > 768) {
    let salvo = null;
    try { salvo = localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE); } catch (e) { /* sem armazenamento: vale a largura */ }
    // Sem escolha da pessoa, o notebook (< 1600px úteis) começa só com ícones.
    const collapsed = salvo === null ? window.innerWidth < 1600 : salvo === "1";
    document.body.classList.toggle("sidebar-collapsed", collapsed);
  }
}

function toggleSidebar() {
  if (window.innerWidth <= 768) {
    const isOpen = document.body.classList.toggle("sidebar-open");
    let backdrop = document.getElementById("sidebar-backdrop");
    if (!backdrop) {
      backdrop = document.createElement("div");
      backdrop.id = "sidebar-backdrop";
      backdrop.className = "sidebar-backdrop";
      document.body.appendChild(backdrop);
      backdrop.addEventListener("click", () => {
        document.body.classList.remove("sidebar-open");
      });
    }
  } else {
    const collapsed = document.body.classList.toggle("sidebar-collapsed");
    try { localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE, collapsed ? "1" : "0"); } catch (e) { /* só não lembra */ }
  }
}

function initSidebarToggle() {
  const sidebar = document.querySelector(".sidebar");
  const main = document.querySelector(".main-content");
  if (!sidebar || !main) return;
  if (document.getElementById("btn-sidebar-toggle")) return;

  applySidebarState();

  // Wrapper para os botões do topo (menu + tema)
  let bar = document.getElementById("topbar-actions");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "topbar-actions";
    bar.className = "topbar-actions";
    main.prepend(bar);
  }

  // Heroicons `bars-3`, mesmo traco 1.5 dos irmaos desta barra. Era
  // `&#9776;` (U+2630, TRIGRAM FOR HEAVEN): um caractere de texto fazendo
  // papel de icone, dimensionado por `font-size` e desenhado pela fonte do
  // sistema — sem relacao de peso nem de tamanho com os SVGs ao lado.
  const ICONE_MENU =
    '<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" d="M3.75 6.75h16.5M3.75 12h16.5m-16.5 5.25h16.5" /></svg>';

  function criarBotao(id, classe) {
    const b = document.createElement("button");
    b.id = id;
    b.type = "button";
    b.className = classe;
    b.title = "Recolher/expandir menu";
    b.setAttribute("aria-label", "Recolher/expandir menu lateral");
    b.innerHTML = ICONE_MENU;
    b.addEventListener("click", toggleSidebar);
    return b;
  }

  // O sanduíche mora NA BARRA LATERAL (pedido de 30/09/2026): é dela que ele
  // trata, e no topo da página ficava solto dos outros utilitários. No
  // celular a barra sai da tela (translateX(-100%)) e levaria o botão junto,
  // então ali continua existindo um no topo — o CSS mostra um ou outro
  // conforme a largura, nunca os dois.
  const header = sidebar.querySelector(".sidebar-header");
  if (header) {
    header.appendChild(criarBotao("btn-sidebar-toggle", "sidebar-toggle-btn sidebar-toggle-btn--lateral"));
  }
  bar.appendChild(criarBotao("btn-sidebar-toggle-mobile", "sidebar-toggle-btn sidebar-toggle-btn--mobile"));

  // O menu rola por dentro em janela baixa: a página atual pode ser um dos
  // últimos itens (Wiki, App autenticador) e abrir fora da vista.
  const ativo = sidebar.querySelector(".sidebar-nav a.active");
  const nav = sidebar.querySelector(".sidebar-nav");
  if (ativo && nav && nav.scrollHeight > nav.clientHeight) {
    nav.scrollTop = Math.max(0, ativo.offsetTop - nav.offsetTop - (nav.clientHeight - ativo.offsetHeight) / 2);
  }
}

/**
 * Uma área rolável precisa ser alcançável por teclado (WCAG 2.1.1) — mas só
 * enquanto de fato rolar. Com 10 linhas por página a tabela cabe inteira, e um
 * `tabindex="0"` fixo criaria uma parada de tabulação que não faz nada, além de
 * poluir a lista de regiões do leitor de tela. Aqui o foco é ligado/desligado
 * conforme a tabela realmente transborde.
 */
function atualizarRegioesRolaveis(raiz) {
  const escopo = raiz || document;
  escopo.querySelectorAll(".table-scroll").forEach((el) => {
    // Abaixo de 768px o container vira `overflow: visible` (layout de cards).
    // Sem esta checagem, `scrollHeight > clientHeight` continuaria verdadeiro
    // num elemento que não rola, criando uma parada de tabulação fantasma.
    const est = window.getComputedStyle(el);
    const podeRolar = /(auto|scroll)/.test(est.overflowY + " " + est.overflowX);
    const rola =
      podeRolar &&
      (el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1);
    if (rola) {
      el.setAttribute("tabindex", "0");
      el.setAttribute("role", "region");
    } else {
      el.removeAttribute("tabindex");
      el.removeAttribute("role");
    }
  });
}

/** Observa mudanças de tamanho das áreas roláveis (troca de página, filtro, resize). */
function initRegioesRolaveis() {
  atualizarRegioesRolaveis();
  const alvos = document.querySelectorAll(".table-scroll");
  if (!alvos.length) return;

  if (typeof ResizeObserver === "function") {
    const ro = new ResizeObserver(() => atualizarRegioesRolaveis());
    alvos.forEach((el) => {
      ro.observe(el);
      const t = el.querySelector("table");
      if (t) ro.observe(t); // o conteúdo muda a cada render da tabela
    });
  } else {
    window.addEventListener("resize", () => atualizarRegioesRolaveis());
  }
}

function ensureGlobalLoadingOverlay() {
  let overlay = document.getElementById("global-loading-overlay");
  if (overlay) return overlay;
  overlay = document.createElement("div");
  overlay.id = "global-loading-overlay";
  overlay.className = "global-loading-overlay";
  overlay.innerHTML = `
    <div class="global-loading-card" role="status" aria-live="polite">
      <div class="global-loading-spinner" aria-hidden="true"></div>
      <div class="global-loading-text" id="global-loading-text">Carregando...</div>
    </div>
  `;
  document.body.appendChild(overlay);
  return overlay;
}

function setGlobalLoading(show, text = "Carregando...") {
  const overlay = ensureGlobalLoadingOverlay();
  const textEl = document.getElementById("global-loading-text");
  if (textEl) textEl.textContent = text;
  overlay.classList.toggle("is-visible", !!show);
}

/**
 * Loading inline – cobre apenas o container indicado (ex.: .table-container).
 * O container recebe position:relative para que o overlay absoluto fique sobre ele.
 * @param {string|HTMLElement} container  id ou elemento do container
 * @param {boolean} show
 * @param {string} [text]
 */
function setTableLoading(container, show, text = "Carregando...") {
  let el = typeof container === "string" ? document.getElementById(container) : container;
  if (!el) return;

  // Ancoramos o loading na área da tabela (não no container inteiro) para não
  // cobrir a toolbar com o campo de busca enquanto os dados carregam.
  // A âncora precisa ser um elemento que NÃO rola: dentro de `.table-scroll` o
  // overlay `inset: 0` resolveria contra a altura total do conteúdo e o spinner
  // ficaria fora da área visível em tabelas longas.
  const anchor = el.querySelector(".table-scroll-anchor");
  if (anchor) {
    el = anchor;
  } else {
    const tableWrapper = el.querySelector('div[style*="overflow-x"]');
    if (tableWrapper) {
      el = tableWrapper;
    } else {
      const tableEl = el.querySelector("table");
      if (tableEl && tableEl.parentElement) {
        el = tableEl.parentElement;
      }
    }
  }

  // Garante que o elemento seja "anchor" para o overlay absoluto
  if (!el.classList.contains("table-loading-anchor")) {
    el.classList.add("table-loading-anchor");
  }

  let overlay = el.querySelector(".table-loading-overlay");
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.className = "table-loading-overlay";
    overlay.innerHTML = `
      <div class="global-loading-card" role="status" aria-live="polite">
        <div class="global-loading-spinner" aria-hidden="true"></div>
        <div class="global-loading-text">Carregando...</div>
      </div>
    `;
    el.appendChild(overlay);
  }

  const textEl = overlay.querySelector(".global-loading-text");
  if (textEl) textEl.textContent = text;
  overlay.classList.toggle("is-visible", !!show);
}

const TOAST_MAX_EMPILHADOS = 3;
const TOAST_PENDENTE_STORAGE = "cg_toast_pendente";

/**
 * Duração proporcional ao tamanho da mensagem, mínimo 4s (`07 §15`).
 * Base de ~55ms por caractere ≈ velocidade de leitura confortável.
 */
function _toastDuracao(message) {
  return Math.min(12000, Math.max(4000, String(message || "").length * 55));
}

/**
 * Exibe uma notificação flutuante (Toast) não bloqueante (WCAG 2.2 AA).
 * Substitui `alert()`: não bloqueia a página nem exige clique para prosseguir.
 * @param {string} message - Texto da notificação (inserido como texto, nunca como HTML)
 * @param {'success'|'error'|'warning'|'info'} [type='info'] - Tipo do toast
 * @param {number} [duration] - ms antes do auto-dismiss; 0 = não fecha sozinho.
 *                              Omitido = calculado pelo tamanho da mensagem.
 */
/**
 * Escapa texto para interpolação segura em HTML.
 *
 * Mora aqui, e não em cada página, por dois motivos que se confirmaram na
 * prática em 16/08/2026:
 *
 * 1. Estava duplicada em SEIS templates, e três páginas mais novas
 *    (dashboard, carteiras e os painéis novos do instalador) a **usavam sem
 *    definir** — `ReferenceError` em todo caminho de render. Não quebrou nos
 *    testes porque eles leem o HTML de origem, não executam o JavaScript.
 * 2. Os dados vêm do CN do certificado, controlado por quem gera o `.pfx`.
 *    A CSP com nonce bloqueia script inline, mas markup injetado ainda
 *    desfigura a tela — e depender só da CSP é ter uma camada de defesa.
 *
 * `textContent` + `innerHTML` faz o navegador escapar: mais curto que uma
 * cadeia de `.replace()` e sem risco de esquecer um caractere.
 */
/**
 * Estado de um certificado -> como ele aparece na tabela.
 *
 * Mora aqui porque o mesmo mapeamento estava escrito DUAS vezes, em
 * `index.html` e `colaborador_certificados.html`. Duas cópias da mesma regra
 * divergem — foi assim que os textos de UI acabaram misturando pt-BR e pt-PT,
 * uma tela por vez, sem nada acusando.
 *
 * O `glifo` é o A2 da auditoria de UI/UX. O texto já bastava para o WCAG 1.4.1
 * (cor não é o único meio: "Ativo"/"Vencido" estão escritos), então isto não é
 * conformidade — é leitura à distância. Numa tabela de centenas de linhas,
 * forma se reconhece antes de palavra, e com deuteranopia (~8% dos homens) o
 * verde e o laranja convergem, deixando só a leitura como saída.
 *
 * Também desfaz uma ambiguidade: `erro` e `fora_do_padrao` dividem a classe
 * `badge-bad`, então eram visualmente idênticos. Agora `!` e `?` os separam.
 */
// Glifos de forma dos badges como SVG de traço (Lucide, 12px, currentColor).
// Eram caracteres de texto (✓ ⚠ ✕ ! ?), que dependem da fonte instalada e
// que o Águia DS não admite como ícone; o SVG desenha igual em toda máquina.
// `aria-hidden` vai no <span> que os envolve (ver badgeStatus).
const BADGE_GLIFOS = {
  check:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>',
  alerta: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>',
  x:      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>',
  ponto:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 8v4"/><path d="M12 16h.01"/></svg>',
  duvida: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/></svg>',
};

const BADGE_STATUS = {
  ativo:          { classe: "badge-ok",      texto: "Ativo",               glifo: BADGE_GLIFOS.check },
  expirando:      { classe: "badge-warning", texto: "Expirando",           glifo: BADGE_GLIFOS.alerta },
  vencido:        { classe: "badge-expired", texto: "Vencido",             glifo: BADGE_GLIFOS.x },
  erro:           { classe: "badge-bad",     texto: "Erro",                glifo: BADGE_GLIFOS.ponto },
  fora_do_padrao: { classe: "badge-bad",     texto: "Falha (sem padrão)", glifo: BADGE_GLIFOS.duvida },
  nao_encontrado: { classe: "badge-bad",     texto: "Não encontrado", glifo: BADGE_GLIFOS.duvida },
};

/**
 * HTML do badge de status. `chave` é uma das de `BADGE_STATUS`.
 *
 * Chave desconhecida vira um badge neutro com o próprio valor escapado — o
 * comportamento que as duas cópias já tinham, e que existe porque `status` vem
 * do servidor e pode ganhar valores novos antes de a tela saber deles.
 *
 * O glifo leva `aria-hidden="true"`: o leitor de tela já lê o texto ao lado, e
 * sem isso anunciaria "marca de seleção Ativo".
 */
/**
 * Badge de AVISO, para o que não é estado de certificado.
 *
 * Existe porque a etiqueta "sem líder" de um departamento tem a mesma forma
 * visual de um badge, mas não pertence a `BADGE_STATUS` — e montar a string
 * `class="badge badge-bad"` à mão no template é justamente o que
 * `test_status_de_certificado_nao_e_montado_a_mao_no_template` proíbe, para a
 * terceira cópia do mapeamento de status não nascer.
 */
function badgeAviso(texto) {
  return (
    '<span class="badge ag-badge badge-bad ag-badge--neutral">' +
    '<span class="badge-glifo" aria-hidden="true">' + BADGE_GLIFOS.ponto + "</span>" +
    esc(texto) +
    "</span>"
  );
}

// Classe equivalente no Águia DS para cada badge legado. Vai junto na string
// desde 22/09/2026: nas telas que carregam aguia-components.css (o Início foi
// a primeira) o badge pinta pelo DS; nas outras a classe .ag-* não tem CSS e
// nada muda. Assim o mapeamento estado→aparência continua num lugar só, que é
// o que `test_status_de_certificado_nao_e_montado_a_mao_no_template` protege.
const BADGE_AGUIA = {
  "badge-ok": "ag-badge--success",
  "badge-warning": "ag-badge--warning",
  "badge-expired": "ag-badge--danger",
  "badge-bad": "ag-badge--neutral",
};

function classesDeBadge(classe) {
  return "badge ag-badge " + classe + " " + (BADGE_AGUIA[classe] || "ag-badge--neutral");
}

// `rotulo` troca só o texto ("A vencer" no lugar de "Expirando" no
// Acompanhamento); classe e glifo continuam os do estado.
function badgeStatus(chave, rotulo) {
  const d = BADGE_STATUS[chave];
  if (!d) {
    return '<span class="' + classesDeBadge("badge-bad") + '">' + esc(chave) + "</span>";
  }
  return (
    '<span class="' + classesDeBadge(d.classe) + '">' +
    '<span class="badge-glifo" aria-hidden="true">' + d.glifo + "</span>" +
    esc(rotulo || d.texto) +
    "</span>"
  );
}

// Escape para HTML, inclusive dentro de ATRIBUTOS. A versão anterior passava
// por `textContent` → `innerHTML`, que escapa só & < >: em `title="${esc(x)}"`
// uma aspa no valor fechava o atributo e abria outro (achado #13 da auditoria
// de 24/09/2026). Tabela fixa, sem DOM: o resultado não depende do navegador.
function esc(v) {
  const tabela = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  return String(v == null ? "" : v).replace(/[&<>"']/g, (c) => tabela[c]);
}

// Uma célula de CSV, pronta para o Excel abrir sem executar nada. Célula que
// começa com = + - @ ou tabulação é lida como FÓRMULA pela planilha (achado
// #14): um titular chamado `=HYPERLINK(...)` no inventário viraria um link ao
// exportar. O apóstrofo na frente é o que a própria planilha usa para dizer
// "isto é texto". Usada pelas três exportações (Início, Histórico, Vencidos)
// — copiar o escape em cada tela foi como o problema apareceu.
function celulaCsv(c) {
  let s = String(c == null ? "" : c);
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  return `"${s.replace(/"/g, '""')}"`;
}

function showToast(message, type = "info", duration) {
  let container = document.getElementById("toast-container");
  if (!container) {
    container = document.createElement("div");
    container.id = "toast-container";
    container.className = "toast-container";
    // Erros interrompem a leitura; sucesso/info esperam uma pausa natural.
    container.setAttribute("aria-live", "polite");
    container.setAttribute("aria-atomic", "false");
    document.body.appendChild(container);
  }

  // Máximo de 3 simultâneos, substituindo os mais antigos (`07 §15`).
  const existentes = container.querySelectorAll(".toast-item");
  for (let i = 0; i <= existentes.length - TOAST_MAX_EMPILHADOS; i++) {
    removeToast(existentes[i]);
  }

  const icons = { success: "✓", error: "⚠", warning: "⚠", info: "ℹ" };

  const toast = document.createElement("div");
  toast.className = `toast-item toast-${type}`;
  if (type === "error") toast.setAttribute("role", "alert");

  const spanIcon = document.createElement("span");
  spanIcon.className = "toast-icon";
  spanIcon.setAttribute("aria-hidden", "true");
  spanIcon.textContent = icons[type] || icons.info;

  // textContent, não innerHTML: mensagens carregam dados de certificado
  // (nome/CN do titular), que são conteúdo controlado por terceiros.
  const spanMsg = document.createElement("span");
  spanMsg.className = "toast-message";
  spanMsg.textContent = String(message == null ? "" : message);

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "toast-close";
  btn.setAttribute("aria-label", "Fechar notificação");
  btn.textContent = "×";
  btn.addEventListener("click", () => removeToast(toast));

  toast.append(spanIcon, spanMsg, btn);
  container.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("is-visible"));

  const ms = duration === undefined ? _toastDuracao(message) : duration;
  if (ms > 0) setTimeout(() => removeToast(toast), ms);
  return toast;
}

function removeToast(toast) {
  if (!toast || !toast.parentNode) return;
  toast.classList.remove("is-visible");
  // Rede de segurança: se a transição não disparar (aba oculta, reduced-motion),
  // o nó seria mantido no DOM indefinidamente.
  const remover = () => {
    if (toast.parentNode) toast.parentNode.removeChild(toast);
  };
  toast.addEventListener("transitionend", remover, { once: true });
  setTimeout(remover, 600);
}

/**
 * Guarda um toast para ser exibido DEPOIS de uma navegação.
 * Usado onde antes havia `alert()` seguido de `window.location.href`: um toast
 * comum apareceria e sumiria junto com a página, sem chance de leitura.
 */
function showToastAfterRedirect(message, type = "info") {
  try {
    sessionStorage.setItem(TOAST_PENDENTE_STORAGE, JSON.stringify({ message, type }));
  } catch (_e) {
    /* sessionStorage indisponível (modo privado antigo): apenas ignora */
  }
}

function _consumirToastPendente() {
  let raw = null;
  try {
    raw = sessionStorage.getItem(TOAST_PENDENTE_STORAGE);
    if (raw) sessionStorage.removeItem(TOAST_PENDENTE_STORAGE);
  } catch (_e) {
    return;
  }
  if (!raw) return;
  try {
    const { message, type } = JSON.parse(raw);
    if (message) showToast(message, type || "info");
  } catch (_e) {
    /* payload corrompido: ignora */
  }
}

/**
 * Estado vazio DENTRO de uma tabela, como linha única com colspan.
 * `renderEmptyState()` substitui o innerHTML do container — em uma tabela isso
 * destruiria o <thead>. Aqui o cabeçalho é preservado, então o usuário continua
 * vendo quais colunas existem.
 */
function renderEmptyRow(tbody, colspan, options = {}) {
  const el = typeof tbody === "string" ? document.getElementById(tbody) : tbody;
  if (!el) return;

  const {
    title = "Nenhum registro encontrado",
    description = "Não há dados para exibir com os filtros atuais.",
    icon = "🔍",
    actionText = null,
    onAction = null,
  } = options;

  el.innerHTML = "";

  const tr = document.createElement("tr");
  // Marcada como linha de estado: o layout de cards no mobile a ignora,
  // senão o estado vazio viraria um "card" com rótulo de coluna.
  tr.className = "cg-state-row";
  const td = document.createElement("td");
  td.colSpan = colspan || 1;
  td.style.padding = "0";
  td.style.border = "0";

  const card = document.createElement("div");
  card.className = "empty-state-card";
  card.style.margin = "0";
  card.style.border = "0";

  const divIcon = document.createElement("div");
  divIcon.className = "empty-state-icon";
  divIcon.setAttribute("aria-hidden", "true");
  divIcon.textContent = icon;

  const h3 = document.createElement("p");
  h3.className = "empty-state-title";
  h3.textContent = title;

  const p = document.createElement("p");
  p.className = "empty-state-desc";
  p.textContent = description;

  card.append(divIcon, h3, p);

  if (actionText && typeof onAction === "function") {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "primary";
    btn.textContent = actionText;
    btn.addEventListener("click", onAction);
    card.appendChild(btn);
  }

  td.appendChild(card);
  tr.appendChild(td);
  el.appendChild(tr);
}

/**
 * Linhas "fantasma" durante o primeiro carregamento (`07 §3`).
 * Preferível ao overlay quando ainda não há dado nenhum na tela: o usuário vê
 * a forma da tabela se montando em vez de um retângulo vazio, e o layout não
 * dá salto quando os dados chegam (CLS).
 */
function renderSkeletonRows(tbody, linhas = 6, colunas = 5) {
  const el = typeof tbody === "string" ? document.getElementById(tbody) : tbody;
  if (!el) return;
  el.setAttribute("aria-busy", "true");
  el.innerHTML = "";
  for (let i = 0; i < linhas; i++) {
    const tr = document.createElement("tr");
    tr.className = "cg-state-row cg-skeleton-row";
    tr.setAttribute("aria-hidden", "true");
    for (let c = 0; c < colunas; c++) {
      const td = document.createElement("td");
      const div = document.createElement("div");
      div.className = "skeleton-cell";
      // Larguras irregulares parecem texto real, não uma grade de blocos.
      div.style.width = [92, 70, 84, 60, 78][(i + c) % 5] + "%";
      td.appendChild(div);
      tr.appendChild(td);
    }
    el.appendChild(tr);
  }
}

function limparSkeleton(tbody) {
  const el = typeof tbody === "string" ? document.getElementById(tbody) : tbody;
  if (el) el.removeAttribute("aria-busy");
}

/**
 * Banner persistente de aviso no topo de um `.table-container` (`07 §16`).
 * Diferente do toast: fica visível até a condição deixar de valer, porque é
 * informação que o usuário precisa consultar no momento em que decide exportar.
 * Passar `mensagem` vazia remove o banner.
 */
function setBannerAviso(container, mensagem, tipo = "warning") {
  const el = typeof container === "string" ? document.getElementById(container) : container;
  if (!el) return;

  let banner = el.querySelector(".cg-banner");

  if (!mensagem) {
    if (banner) banner.remove();
    return;
  }

  if (!banner) {
    banner = document.createElement("div");
    banner.className = "cg-banner";
    banner.setAttribute("role", "status");

    const span = document.createElement("span");
    span.className = "cg-banner__icon";
    span.setAttribute("aria-hidden", "true");
    span.textContent = "⚠";

    const txt = document.createElement("span");
    txt.className = "cg-banner__text";

    banner.append(span, txt);

    // Logo acima da área da tabela, depois da toolbar — onde o olho já está
    // quando o usuário procura o botão de exportar.
    const alvo = el.querySelector(".table-scroll-anchor");
    if (alvo) el.insertBefore(banner, alvo);
    else el.appendChild(banner);
  }

  banner.className = "cg-banner cg-banner--" + tipo;
  banner.querySelector(".cg-banner__text").textContent = mensagem;
}

/** Mensagem padrão de limite de exportação, ou null se não há truncamento. */
function mensagemLimiteExportacao(pg) {
  if (!pg) return null;
  const max = Number(pg.export_max) || 0;
  const total = Number(pg.total_itens) || 0;
  if (!max || total <= max) return null;
  return (
    "Este filtro tem " +
    total.toLocaleString("pt-BR") +
    " registros, mas a exportação envia no máximo " +
    max.toLocaleString("pt-BR") +
    ". Refine os filtros para exportar tudo."
  );
}

/**
 * Renderiza um estado vazio ilustrado e acionável em tabelas ou containers.
 * @param {HTMLElement|string} target - Container alvo
 * @param {Object} options - Configurações do empty state
 */
function renderEmptyState(target, { title = "Nenhum registro encontrado", description = "Não há dados para exibir no momento.", icon = "&#128269;", actionText = null, onAction = null }) {
  const container = typeof target === 'string' ? document.getElementById(target) : target;
  if (!container) return;

  // `icon` fica sem escape de propósito: é entidade HTML vinda do código
  // (&#128269;), não dado de usuário. O resto passa por `esc` -- título e
  // descrição chegam a carregar nome de titular em algumas telas.
  const html = `
    <div class="empty-state-card">
      <div class="empty-state-icon">${icon}</div>
      <h3 class="empty-state-title">${esc(title)}</h3>
      <p class="empty-state-desc">${esc(description)}</p>
      ${actionText ? `<button type="button" class="primary empty-state-btn">${esc(actionText)}</button>` : ''}
    </div>
  `;
  container.innerHTML = html;

  if (actionText && typeof onAction === 'function') {
    const btn = container.querySelector('.empty-state-btn');
    if (btn) btn.addEventListener('click', onAction);
  }
}

/** Lista de página (janela de até `maxBotões`) igual ao modelo Histórico/Início/Vencidos. */
function cgWindowPaginas(totalPaginas, paginaAtual, maxBotões) {
  const mb = typeof maxBotões === "number" ? maxBotões : 5;
  const total = Math.max(1, Number(totalPaginas) || 1);
  let atual = Number(paginaAtual) || 1;
  atual = Math.min(Math.max(1, atual), total);
  if (total <= mb) {
    const a = [];
    for (let i = 1; i <= total; i++) a.push(i);
    return a;
  }
  let start = atual - Math.floor(mb / 2);
  start = Math.max(1, Math.min(start, total - mb + 1));
  const out = [];
  for (let j = 0; j < mb; j++) out.push(start + j);
  return out;
}

function _cgResolveEl(sel) {
  return typeof sel === "string" ? document.getElementById(sel) : sel;
}

/** Esconde barra cg-page-nav (sem números, ex.: sem dados). */
function cgPageNavHide(bar, ul, metaOptional) {
  const b = _cgResolveEl(bar);
  const u = _cgResolveEl(ul);
  const m = metaOptional != null ? _cgResolveEl(metaOptional) : null;
  if (b) b.classList.remove("is-visible");
  if (u) u.querySelectorAll("li[data-cg-page-num]").forEach((node) => node.remove());
  if (m) m.textContent = "";
}

/**
 * Atualiza navegação .cg-page-nav (texto meta, botões numerados, estado Anterior/Seguinte).
 * Manténha handlers em btn prev/next definidos pela página (só atualiza disabled).
 *
 * opts.pg — { pagina, total_paginas, total_itens }; se null/`total_paginas` omitido → esconde.
 */
function cgPageNavRefresh(opts) {
  const bar = _cgResolveEl(opts.bar);
  const metaEl = _cgResolveEl(opts.meta);
  const ul = _cgResolveEl(opts.ul);
  const liNext = _cgResolveEl(opts.liNext);
  const btnPrev = _cgResolveEl(opts.prev);
  const btnNext = _cgResolveEl(opts.next);
  if (!bar || !metaEl || !ul || !liNext || !btnPrev || !btnNext) return;

  const pgRaw = opts.pg;
  if (!pgRaw || pgRaw.total_paginas == null) {
    bar.classList.remove("is-visible");
    ul.querySelectorAll("li[data-cg-page-num]").forEach((n) => n.remove());
    metaEl.textContent = "";
    return;
  }

  let totalPaginas = Math.max(1, Number(pgRaw.total_paginas) || 1);
  let pagina = Number(pgRaw.pagina) || 1;
  pagina = Math.min(Math.max(1, pagina), totalPaginas);
  const totalItens = pgRaw.total_itens != null ? Number(pgRaw.total_itens) : 0;
  const synthetic = { pagina, total_paginas: totalPaginas, total_itens: totalItens };

  const hideSingle = opts.hideWhenSingle !== false;
  if (hideSingle && totalPaginas <= 1) {
    bar.classList.remove("is-visible");
    ul.querySelectorAll("li[data-cg-page-num]").forEach((n) => n.remove());
    metaEl.textContent = "";
    btnPrev.disabled = true;
    btnNext.disabled = true;
    return;
  }

  bar.classList.add("is-visible");

  metaEl.textContent =
    typeof opts.metaFormatter === "function"
      ? opts.metaFormatter(synthetic)
      : `Página ${synthetic.pagina} de ${synthetic.total_paginas} · ${synthetic.total_itens} registro(s)`;

  ul.querySelectorAll("li[data-cg-page-num]").forEach((node) => node.remove());

  const mb = opts.maxButtons != null ? opts.maxButtons : 5;
  const go = typeof opts.goToPage === "function" ? opts.goToPage : null;

  cgWindowPaginas(totalPaginas, pagina, mb).forEach((pnum) => {
    const li = document.createElement("li");
    li.setAttribute("data-cg-page-num", "1");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = String(pnum);
    const cur = pnum === synthetic.pagina;
    btn.className = "cg-page-link cg-page-link--square" + (cur ? " cg-page-link--current" : "");
    if (cur) {
      btn.setAttribute("aria-current", "page");
      btn.disabled = true;
    } else if (go) {
      btn.addEventListener("click", () => go(pnum));
    }
    li.appendChild(btn);
    ul.insertBefore(li, liNext);
  });

  btnPrev.disabled = synthetic.pagina <= 1;
  btnNext.disabled = synthetic.pagina >= synthetic.total_paginas;
}

/* ══════════════════════════════════════════════════════════════════════════
   Copiar (.ag-copiar, seção 39 do DS)

   Copiar não muda nada na tela, então precisa de retorno escrito: o rótulo do
   botão vira "Copiado" por 1,6s e volta. Os botões nascem ocultos no CSS e só
   aparecem quando a área de transferência existe (<html class="ag-tem-clipboard">)
   — sem ela, um botão de copiar mente. Um só ouvinte delegado no documento
   serve a botões criados depois pelo JS da página.
   ══════════════════════════════════════════════════════════════════════════ */

function cgCopiarInit() {
  if (document.documentElement._cgCopiar) return;
  document.documentElement._cgCopiar = true;
  if (navigator.clipboard && window.isSecureContext) {
    document.documentElement.classList.add("ag-tem-clipboard");
  }
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest && ev.target.closest(".ag-copiar[data-copiar]");
    if (!btn || !navigator.clipboard) return;
    ev.preventDefault();
    const texto = btn.getAttribute("data-copiar") || "";
    navigator.clipboard.writeText(texto).then(() => {
      const rotulo = btn.querySelector(".cg-btn__rotulo") || btn;
      if (rotulo._cgAntes == null) rotulo._cgAntes = rotulo.textContent;
      rotulo.textContent = "Copiado";
      btn.setAttribute("data-copiado", "1");
      clearTimeout(btn._cgTimer);
      btn._cgTimer = setTimeout(() => {
        rotulo.textContent = rotulo._cgAntes;
        btn.removeAttribute("data-copiado");
      }, 1600);
    }).catch(() => {
      const rotulo = btn.querySelector(".cg-btn__rotulo") || btn;
      if (rotulo._cgAntes == null) rotulo._cgAntes = rotulo.textContent;
      rotulo.textContent = "Não copiou";
      clearTimeout(btn._cgTimer);
      btn._cgTimer = setTimeout(() => { rotulo.textContent = rotulo._cgAntes; }, 1600);
    });
  });
}

/* ══════════════════════════════════════════════════════════════════════════
   Troca de senha obrigatória

   Vive aqui, e não numa tela, porque precisa existir em TODAS: a pessoa entra
   e cai onde estava antes, ou digita uma URL direto. Amarrar isto ao login
   deixaria qualquer outra porta aberta.

   Quem manda é o servidor. `require_auth` responde 403 com o cabeçalho
   `X-Senha-Provisoria` em qualquer rota que não seja a da troca, e o
   interceptor abaixo reage. A tela não decide nada — só reage ao que já foi
   recusado. Um modal que a própria página decidisse mostrar seria contornável
   fechando o modal.
   ══════════════════════════════════════════════════════════════════════════ */

let _senhaModalAberto = false;

function _fecharSessaoPorSenhaTrocada() {
  // Trocar a senha carimba `senha_alterada_em`, e o token atual passa a ser
  // anterior a isso — ele morre na requisição seguinte. Levar ao login é o
  // desfecho honesto, e não um efeito colateral a esconder.
  showToastAfterRedirect("Senha alterada. Entre com a nova senha.", "success");
  logout();
}

function abrirTrocaDeSenhaObrigatoria() {
  if (_senhaModalAberto) return;
  _senhaModalAberto = true;

  const dlg = document.createElement("dialog");
  dlg.className = "modal";
  dlg.id = "modal-senha-obrigatoria";
  dlg.innerHTML = `
    <form class="modal__form" id="form-senha-obrigatoria">
      <div class="modal__head">
        <h2>Defina sua senha</h2>
        <p class="modal__sub">
          A senha atual foi definida por outra pessoa. Escolha uma que só você
          saiba para continuar usando o portal.
        </p>
      </div>
      <div class="modal__body">
        <div class="modal__erro" id="so-erro" role="alert"></div>
        <div class="modal__campo">
          <label for="so-atual">Senha atual</label>
          <input type="password" id="so-atual" required autocomplete="current-password">
        </div>
        <div class="modal__campo">
          <label for="so-nova">Nova senha</label>
          <div class="campo-senha">
            <input type="password" id="so-nova" required minlength="12"
                   autocomplete="new-password" placeholder="mínimo 12 caracteres">
            <button type="button" class="btn-olho" id="so-olho"
                    aria-controls="so-nova" aria-pressed="false"
                    aria-label="Mostrar senha">&#128065;</button>
          </div>
        </div>
        <div class="modal__campo">
          <label for="so-conf">Repita a nova senha</label>
          <input type="password" id="so-conf" required minlength="12" autocomplete="new-password">
        </div>
      </div>
      <div class="modal__foot">
        <button type="button" class="btn-action" id="so-sair">Sair</button>
        <button type="submit" class="primary" id="so-salvar">Definir senha</button>
      </div>
    </form>`;
  document.body.appendChild(dlg);

  const erro = (t) => {
    const el = dlg.querySelector("#so-erro");
    el.textContent = t || "";
    el.setAttribute("data-visivel", t ? "1" : "0");
  };

  // NÃO há botão de fechar, e o Esc é bloqueado: a alternativa a definir a
  // senha é sair, não é ficar. Deixar fechar devolveria a pessoa a um portal
  // em que nada responde — todas as rotas recusam com 403 — e o sintoma seria
  // "o sistema não carrega nada", sem dizer por quê.
  dlg.addEventListener("cancel", (e) => e.preventDefault());
  dlg.querySelector("#so-sair").addEventListener("click", () => logout());

  dlg.querySelector("#so-olho").addEventListener("click", () => {
    const campo = dlg.querySelector("#so-nova");
    const btn = dlg.querySelector("#so-olho");
    const revelado = campo.type === "text";
    campo.type = revelado ? "password" : "text";
    btn.setAttribute("aria-pressed", String(!revelado));
    btn.setAttribute("aria-label", revelado ? "Mostrar senha" : "Ocultar senha");
    campo.focus();
  });

  dlg.querySelector("#form-senha-obrigatoria").addEventListener("submit", async (e) => {
    e.preventDefault();
    const atual = dlg.querySelector("#so-atual").value;
    const nova = dlg.querySelector("#so-nova").value;
    const conf = dlg.querySelector("#so-conf").value;
    if (nova !== conf) {
      erro("As duas senhas não são iguais.");
      dlg.querySelector("#so-conf").focus();
      return;
    }
    const btn = dlg.querySelector("#so-salvar");
    btn.disabled = true;
    btn.textContent = "Salvando...";
    erro("");
    try {
      // `originalFetch`, e não `fetch`: o interceptor abaixo reabriria este
      // mesmo modal ao ver o 403 de uma senha atual errada.
      const r = await originalFetch("/api/senha/trocar", {
        method: "POST",
        headers: getHeaders(true),
        body: JSON.stringify({ senha_atual: atual, nova_senha: nova }),
      });
      if (!r.ok) {
        let d = {};
        try { d = await r.json(); } catch (_) {}
        erro(d.detail || "Não foi possível trocar a senha.");
        return;
      }
      dlg.close();
      dlg.remove();
      _fecharSessaoPorSenhaTrocada();
    } catch (_) {
      erro("Erro de conexão com o servidor.");
    } finally {
      btn.disabled = false;
      btn.textContent = "Definir senha";
    }
  });

  dlg.showModal();
  dlg.querySelector("#so-atual").focus();
}

// ── App autenticador (login em dois passos, 10/10/2026) ──────────────
// A saída do login quando o código por e-mail não chega. Cadastrar e remover
// pedem a senha atual: com a sessão aberta, quem sentasse na cadeira
// cadastraria o próprio celular. O segredo aparece uma vez só, como texto
// (sem QR: o portal não carrega biblioteca de terceiros para isso).
function abrirAppAutenticador() {
  // Na Configuração o cadastro tem aba própria: abre a aba, não o modal.
  if (document.getElementById("sec-autenticador")) { location.href = "/configuracao?aba=autenticador"; return; }
  if (document.getElementById("modal-app-autenticador")) return;
  const dlg = document.createElement("dialog");
  dlg.className = "modal";
  dlg.id = "modal-app-autenticador";
  dlg.innerHTML = `
    <form class="modal__form" id="form-app-aut" novalidate>
      <div class="modal__head">
        <h2>App autenticador</h2>
        <p class="modal__sub" id="aa-sub">Carregando…</p>
      </div>
      <div class="modal__body">
        <div class="modal__erro" id="aa-erro" role="alert"></div>
        <div class="modal__campo" id="aa-campo-senha" hidden>
          <label for="aa-senha">Senha atual</label>
          <input type="password" id="aa-senha" autocomplete="current-password">
        </div>
        <div id="aa-cadastro" hidden>
          <p class="modal__sub" id="aa-instrucao"></p>
          <p id="aa-qr-caixa" hidden style="text-align:center;margin:12px 0;">
            <img id="aa-qr" alt="QR para cadastrar o portal no app autenticador" width="220" height="220"
                 style="background:#fff;padding:8px;border-radius:8px;image-rendering:pixelated;">
          </p>
          <p><code id="aa-segredo" style="font-size:1.1em;letter-spacing:0.05em;user-select:all;"></code></p>
          <p><a id="aa-link" href="#">Abrir no app deste aparelho</a></p>
          <div class="modal__campo">
            <label for="aa-codigo">Código que o app mostra</label>
            <input type="text" id="aa-codigo" inputmode="numeric" pattern="[0-9]{6}" maxlength="6"
                   autocomplete="one-time-code" placeholder="000000">
          </div>
        </div>
      </div>
      <div class="modal__foot">
        <button type="button" class="btn-action" id="aa-fechar">Fechar</button>
        <button type="submit" class="primary" id="aa-acao" hidden></button>
      </div>
    </form>`;
  document.body.appendChild(dlg);
  dlg.querySelector("#aa-fechar").addEventListener("click", () => { dlg.close(); dlg.remove(); });
  dlg.addEventListener("close", () => dlg.remove());
  dlg.showModal();
  ligarAppAutenticador(dlg);
}

// Liga o cadastro aos elementos aa-* dentro de `raiz` (o modal ou a aba da
// Configuração).
function ligarAppAutenticador(raiz) {
  const q = (s) => raiz.querySelector(s);
  let etapa = "";
  const erro = (t) => { q("#aa-erro").textContent = t || ""; q("#aa-erro").setAttribute("data-visivel", t ? "1" : "0"); };
  q("#aa-instrucao").textContent = "No app, adicione uma conta e leia o QR ou digite a chave. Os dois aparecem só agora.";

  function mostrar(novaEtapa, dados) {
    etapa = novaEtapa;
    erro("");
    const acao = q("#aa-acao");
    acao.hidden = false;
    q("#aa-campo-senha").hidden = !(etapa === "inativo" || etapa === "ativo");
    q("#aa-cadastro").hidden = etapa !== "cadastro";
    q("#aa-senha").value = "";
    if (etapa === "inativo") {
      q("#aa-sub").textContent = "Com o app cadastrado, você entra com o código dele quando o código por e-mail não chegar.";
      acao.textContent = "Cadastrar app";
      q("#aa-senha").focus();
    } else if (etapa === "ativo") {
      q("#aa-sub").textContent = "Ativo nesta conta. Para trocar de celular, remova e cadastre de novo.";
      acao.textContent = "Remover app";
      q("#aa-senha").focus();
    } else if (etapa === "cadastro") {
      q("#aa-sub").textContent = "Falta confirmar com o código do app.";
      q("#aa-segredo").textContent = dados.segredo;
      // Só imagem `data:` gerada pelo próprio servidor; sem ela, fica a chave.
      const qr = typeof dados.qr === "string" && dados.qr.startsWith("data:image/svg+xml") ? dados.qr : "";
      q("#aa-qr-caixa").hidden = !qr;
      if (qr) q("#aa-qr").src = qr;
      q("#aa-link").href = dados.uri;
      acao.textContent = "Confirmar";
      q("#aa-codigo").value = "";
      q("#aa-codigo").focus();
    } else if (etapa === "pronto") {
      q("#aa-sub").textContent = "Pronto. No login, use “Usar o código do app autenticador”.";
      acao.hidden = true;
    }
  }

  async function chamar(url, corpo) {
    const r = await fetch(url, { method: "POST", headers: getHeaders(true), body: JSON.stringify(corpo) });
    let d = {};
    try { d = await r.json(); } catch (_) {}
    return { ok: r.ok, d };
  }

  q("#form-app-aut").addEventListener("submit", async (e) => {
    e.preventDefault();
    const acao = q("#aa-acao");
    acao.disabled = true;
    erro("");
    try {
      if (etapa === "inativo" || etapa === "ativo") {
        const url = etapa === "inativo" ? "/api/users/me/app-autenticador/iniciar" : "/api/users/me/app-autenticador/remover";
        const { ok, d } = await chamar(url, { senha_atual: q("#aa-senha").value });
        if (!ok) { erro(d.detail || "Não foi possível concluir."); return; }
        if (etapa === "inativo") mostrar("cadastro", d);
        else { q("#aa-qr").removeAttribute("src"); mostrar("inativo"); }
      } else if (etapa === "cadastro") {
        const { ok, d } = await chamar("/api/users/me/app-autenticador/confirmar", { codigo: q("#aa-codigo").value.trim() });
        if (!ok) { erro(d.detail || "Código não confere."); return; }
        mostrar("pronto");
      }
    } catch (_) {
      erro("Erro de conexão com o servidor.");
    } finally {
      acao.disabled = false;
    }
  });

  fetch("/api/users/me/app-autenticador", { headers: getHeaders() })
    .then((r) => (r.ok ? r.json() : Promise.reject(r)))
    .then((d) => mostrar(d.ativo ? "ativo" : "inativo"))
    .catch(() => erro("Não foi possível consultar o app autenticador agora."));
}

// Interceptar todas as requisições para verificar 401 e senha provisória
const originalFetch = window.fetch;
window.fetch = async (...args) => {
    const response = await originalFetch(...args);
    if (response.status === 401 && !window.location.pathname.includes('/login')) {
        logout("sessao");
    }
    // Cabeçalho, e não o texto da mensagem: casar por string quebraria assim
    // que alguém reescrevesse a frase, e o modal simplesmente pararia de
    // aparecer — sem erro, com a pessoa vendo um portal que não responde.
    if (response.status === 403 && response.headers.get("X-Senha-Provisoria")) {
        abrirTrocaDeSenhaObrigatoria();
    }
    return response;
};

/** Tema em vigor quando o usuário nunca escolheu manualmente: o do sistema. */
function temaDoSistema() {
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
    ? "dark"
    : "light";
}

/**
 * Aplica o tema.
 * `theme` nulo/ausente = "seguir o sistema": o atributo data-theme é REMOVIDO.
 * Setar data-theme="light" nesse caso (comportamento anterior) anulava o bloco
 * `@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) }`,
 * de modo que todo usuário com sistema escuro recebia a interface clara.
 */
function applyTheme(theme) {
  const btn = document.getElementById("btn-theme-toggle");
  const sunIcon = `<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" d="M12 3v2.25m6.364.386l-1.591 1.591M21 12h-2.25m-.386 6.364l-1.591-1.591M12 18.75V21m-4.773-4.227l-1.591 1.591M5.25 12H3m4.227-4.773L5.636 5.636M15.75 12a3.75 3.75 0 11-7.5 0 3.75 3.75 0 017.5 0z" /></svg>`;
  const moonIcon = `<svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" aria-hidden="true"><path stroke-linecap="round" stroke-linejoin="round" d="M21.752 15.002A9.718 9.718 0 0118 15.75c-5.385 0-9.75-4.365-9.75-9.75 0-1.33.266-2.597.748-3.752A9.753 9.753 0 003 11.25C3 16.635 7.365 21 12.75 21a9.753 9.753 0 009.002-5.998z" /></svg>`;

  if (theme === "dark" || theme === "light") {
    document.documentElement.setAttribute("data-theme", theme);
  } else {
    document.documentElement.removeAttribute("data-theme");
  }

  if (!btn) return;

  // O ícone precisa refletir o tema EM VIGOR, não o preferido — senão, no modo
  // "seguir o sistema" com SO escuro, o botão ofereceria "ativar modo escuro".
  const emVigor = theme === "dark" || theme === "light" ? theme : temaDoSistema();
  const seguindoSistema = theme !== "dark" && theme !== "light";
  const sufixo = seguindoSistema ? " (seguindo o sistema)" : "";

  // No menu da conta (25/11/2026) o item mostra ícone e texto; no topo da
  // página (telas sem a barra lateral) continua só o ícone.
  const comTexto = btn.classList.contains("sidebar-conta__tema");
  if (emVigor === "dark") {
    btn.innerHTML = sunIcon + (comTexto ? "Tema claro" : "");
    btn.title = "Ativar modo claro" + sufixo;
    btn.setAttribute("aria-label", "Ativar modo claro" + sufixo);
  } else {
    btn.innerHTML = moonIcon + (comTexto ? "Tema escuro" : "");
    btn.title = "Ativar modo escuro" + sufixo;
    btn.setAttribute("aria-label", "Ativar modo escuro" + sufixo);
  }
}

function initThemeToggle() {
  // Desde 25/11/2026 o botão nasce no menu da conta (_sidebar.html). Só uma
  // tela sem a barra lateral ganha o botão antigo, no topo da página.
  let btn = document.getElementById("btn-theme-toggle");
  if (btn && btn.dataset.ligado) return;
  if (!btn) {
    let bar = document.getElementById("topbar-actions");
    if (!bar) {
      const main = document.querySelector(".main-content");
      if (!main) return;
      bar = document.createElement("div");
      bar.id = "topbar-actions";
      bar.className = "topbar-actions";
      main.prepend(bar);
    }
    btn = document.createElement("button");
    btn.id = "btn-theme-toggle";
    btn.type = "button";
    btn.className = "sidebar-toggle-btn theme-toggle-btn";
    bar.appendChild(btn);
  }
  btn.dataset.ligado = "1";

  btn.addEventListener("click", () => {
    const armazenado = localStorage.getItem("cert_robot_theme");
    const emVigor = armazenado === "dark" || armazenado === "light" ? armazenado : temaDoSistema();
    const proximo = emVigor === "dark" ? "light" : "dark";

    if (proximo === temaDoSistema()) {
      // Voltou a coincidir com o SO: devolvemos o controle ao sistema em vez de
      // congelar a escolha, para que o usuário acompanhe o modo noturno automático.
      localStorage.removeItem("cert_robot_theme");
      applyTheme(null);
    } else {
      localStorage.setItem("cert_robot_theme", proximo);
      applyTheme(proximo);
    }
  });

  applyTheme(localStorage.getItem("cert_robot_theme"));

  // Enquanto o usuário estiver seguindo o sistema, acompanhar a troca em tempo real
  // (ex.: modo noturno automático do Windows/macOS virando ao anoitecer).
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const aoMudarSistema = () => {
      if (!localStorage.getItem("cert_robot_theme")) applyTheme(null);
    };
    if (mq.addEventListener) mq.addEventListener("change", aoMudarSistema);
    else if (mq.addListener) mq.addListener(aoMudarSistema);
  }
}

/** Atualiza o badge e o nome acessível do sino a partir dos totais. */
// Filtro do sino (30/09/2026): "todos" | "novo" | "expiring" | "expired".
// Vive só nesta aba, em memória: é um recorte de leitura, não uma
// preferência — reabrir o painel volta a "todos", que é onde a contagem do
// selo e a lista concordam.
let _filtroNotif = "todos";
let _ultimoPayloadNotif = null;
// Número da última busca disparada: a resposta de uma busca antiga (o poll
// de 60s, ou um chip clicado antes) é descartada se outra saiu depois.
let _seqNotif = 0;

/** Para onde o cartão leva: vencido vai à lista de vencidos; novo e
 *  expirando estão no Início, que é onde se instala. A busca é o documento
 *  (só dígitos, que as duas telas casam), ou o nome quando não houver. */
function _destinoDaNotificacao(it) {
  // Aviso do próprio portal (03/10/2026) já diz para onde vai.
  if (it.href) return String(it.href);
  const doc = String(it.documento || "").replace(/\D/g, "");
  const termo = doc || String(it.nome || "").trim();
  if (!termo) return null;
  if (it.tipo === "expired") return "/?status=vencidos&busca=" + encodeURIComponent(termo);
  return "/?busca=" + encodeURIComponent(termo);
}

function _aplicarBadgeNotificacoes(dados) {
  const badge = document.getElementById("notification-badge");
  const btn = document.getElementById("btn-notifications-toggle");
  if (!badge) return;

  // Contamos só o que está dentro da janela de ação. Antes o badge exibia o
  // total (519), que incluía centenas de certificados vencidos há 1 a 2 anos —
  // um número que nunca baixava e por isso deixava de ser sinal.
  const n = Number(dados && dados.total_acionavel) || 0;

  if (n > 0) {
    badge.textContent = n > 99 ? "99+" : String(n);
    badge.style.display = "flex";
  } else {
    badge.style.display = "none";
  }

  // Sem nada para ler, o botão não aparece: "Li todos" sobre zero avisos é
  // uma ação sem efeito, e o lugar dele é ao lado de uma lista cheia.
  const btnLidas = document.getElementById("btn-notif-lidas");
  if (btnLidas) btnLidas.hidden = n === 0;

  if (btn) {
    // A contagem precisa chegar ao leitor de tela: o aria-label era fixo.
    // O número escrito no selo vale para quem enxerga; o nome acessível
    // carrega a mesma contagem, no vocabulário do DS (seção 39).
    btn.setAttribute(
      "aria-label",
      n > 0
        ? `Notificações, ${n} não lida${n === 1 ? "" : "s"}`
        : "Notificações, nenhuma não lida"
    );
  }
}

/** Um item da lista, montado no DOM (nunca innerHTML: `nome` vem do CN do certificado). */
function _criarItemNotificacao(it) {
  const div = document.createElement("div");
  const classePorTipo = { expired: "notif-expired", expiring: "notif-expiring", novo: "notif-novo", sistema: "notif-expiring" };
  div.className = "notification-item " + (classePorTipo[it.tipo] || "notif-expiring");

  // O cartão inteiro leva à tela certa, já filtrada por este certificado
  // (30/09/2026). É um `div` com papel de link, e não um `<a>`, porque dentro
  // dele vive o botão "marcar como lida" — link com botão dentro é inválido.
  const destino = _destinoDaNotificacao(it);
  if (destino) {
    div.setAttribute("role", "link");
    div.tabIndex = 0;
    div.dataset.href = destino;
    div.title = it.tipo === "sistema" ? "Abrir a Configuração" : it.tipo === "expired" ? "Abrir em Vencidos" : "Abrir no Início";
    const ir = () => { window.location.href = destino; };
    div.addEventListener("click", (e) => {
      if (e.target.closest("button, a")) return;
      ir();
    });
    div.addEventListener("keydown", (e) => {
      if (e.target !== div) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        ir();
      }
    });
  }

  const header = document.createElement("div");
  header.className = "notif-item-header";

  const tipo = document.createElement("span");
  tipo.className = "notif-badge-type";
  const dias = Number(it.dias_restantes);
  if (it.tipo === "novo") {
    const np = Number(it.dias_na_pasta) || 0;
    tipo.textContent = np <= 0 ? "Novo hoje" : np === 1 ? "Novo ontem" : `Novo há ${np}d`;
  } else if (it.tipo === "expired") {
    tipo.textContent = dias === 0 ? "Venceu hoje" : `Venceu há ${Math.abs(dias)}d`;
  } else {
    tipo.textContent = dias === 0 ? "Vence hoje" : `Vence em ${dias}d`;
  }

  const data = document.createElement("span");
  data.className = "notif-date";
  const d = new Date(it.vencimento);
  data.textContent = isNaN(d.getTime()) ? "—" : d.toLocaleDateString("pt-BR");
  if (it.tipo === "novo" && !isNaN(d.getTime())) data.title = "Vencimento";

  header.append(tipo, data);

  // "Marcar como lida", um a um (30/09/2026): o "Li todos" do cabeçalho
  // esconde tudo de uma vez; quem quer tratar um aviso e deixar os outros à
  // vista precisa disto. A chave vai para o servidor, que só grava se o aviso
  // estiver mesmo entre os pendentes desta pessoa.
  if (it.chave && it.acionavel !== false) {
    const lida = document.createElement("button");
    lida.type = "button";
    lida.className = "notif-item-lida-btn";
    lida.title = "Marcar como lida";
    lida.setAttribute("aria-label", "Marcar como lida: " + (it.nome || "certificado"));
    lida.innerHTML =
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
    lida.addEventListener("click", (e) => {
      // O item vive dentro do dropdown, que fecha ao clique de fora.
      e.stopPropagation();
      void marcarNotificacaoLida(it.chave, lida, div);
    });
    header.appendChild(lida);
  }

  const nome = document.createElement("div");
  nome.className = "notif-message";
  nome.textContent = it.nome || "Certificado sem nome";

  const doc = document.createElement("div");
  doc.className = "notif-doc";
  doc.textContent = it.tipo === "sistema" ? (it.mensagem || it.documento || "") : "Doc: " + (it.documento || "—");

  div.append(header, nome, doc);

  // Duplicidade não é escondida: o mesmo certificado em N arquivos vira uma
  // linha só, mas a contagem fica visível.
  const oc = Number(it.ocorrencias) || 1;
  if (oc > 1) {
    const dup = document.createElement("div");
    dup.className = "notif-doc";
    dup.textContent = `Encontrado em ${oc} arquivos`;
    div.appendChild(dup);
  }

  return div;
}

function _criarSecaoNotificacoes(titulo, total, itens) {
  const frag = document.createDocumentFragment();

  const h = document.createElement("p");
  h.className = "notif-section-title";
  h.textContent = total > itens.length ? `${titulo} (${itens.length} de ${total})` : `${titulo} (${total})`;
  frag.appendChild(h);

  itens.forEach((it) => frag.appendChild(_criarItemNotificacao(it)));
  return frag;
}

/**
 * "Li todos": esconde os avisos que estão no sino agora.
 *
 * QUEM decide o que marcar é o servidor. Mandar as chaves daqui marcaria como
 * lido um aviso que apareceu entre a abertura do dropdown e o clique — e ele
 * sumiria sem nunca ter sido visto.
 *
 * O certificado volta quando cruzar o próximo prazo: a marca é por (aviso), e
 * não por (certificado). É a mesma chave que o e-mail usa para decidir se
 * reforça, então as duas coisas concordam sobre o que é "um aviso".
 */
/** Marca UM aviso como lido e recarrega a lista (o servidor diz o que sobrou). */
async function marcarNotificacaoLida(chave, btn, item) {
  btn.disabled = true;
  item.classList.add("notification-item--marcando");
  try {
    const r = await fetch("/api/colaborador/notificacoes/lida", {
      method: "POST",
      headers: getHeaders(true),
      body: JSON.stringify({ chave }),
    });
    if (!r.ok) throw new Error(String(r.status));
    await fetchNotifications();
  } catch (e) {
    item.classList.remove("notification-item--marcando");
    btn.disabled = false;
    btn.title = "Não foi possível marcar. Tente de novo.";
  }
}

async function marcarNotificacoesLidas() {
  const btn = document.getElementById("btn-notif-lidas");
  if (!btn) return;
  const rotulo = btn.textContent;
  btn.disabled = true;
  btn.textContent = "…";
  try {
    const r = await fetch("/api/colaborador/notificacoes/lidas", {
      method: "POST",
      headers: getHeaders(true),
    });
    if (!r.ok) throw new Error(String(r.status));
    // Recarrega em vez de esvaziar a lista na mão: o servidor é quem sabe o
    // que sobrou, e limpar aqui inventaria um estado que ele não confirmou.
    await fetchNotifications();
  } catch (e) {
    btn.textContent = "Não foi possível";
    setTimeout(() => {
      btn.textContent = rotulo;
      btn.disabled = false;
    }, 2500);
    return;
  }
  btn.textContent = rotulo;
  btn.disabled = false;
}

/** Pinta a lista a partir do último payload, respeitando o filtro do sino. */
function _renderizarNotificacoes(data) {
  const body = document.getElementById("notifications-body");
  if (!body) return;
  const items = (data && data.itens) || [];

  // Os chips mostram a contagem de cada recorte; um recorte vazio fica
  // desabilitado em vez de sumir, para a barra não pular de tamanho.
  const contagens = {
    todos: items.length,
    novo: Number(data && data.total_novos) || 0,
    expiring: Number(data && data.total_expirando) || 0,
    expired: Number(data && data.total_vencidos) || 0,
  };
  const filtros = document.getElementById("notif-filtros");
  // Um filtro cujo recorte ficou vazio (o último "novo" foi marcado como
  // lido) volta para "todos" e busca de novo: a lista que chegou era só
  // daquele tipo, e mostrá-la vazia diria "tudo em dia" com 47 expirando.
  if (_filtroNotif !== "todos" && !contagens[_filtroNotif] && Number(data && data.total) > 0) {
    _filtroNotif = "todos";
    void fetchNotifications();
    return;
  }
  if (filtros) {
    filtros.hidden = !(Number(data && data.total) > 0);
    filtros.querySelectorAll("[data-filtro]").forEach((b) => {
      const f = b.dataset.filtro;
      const n = contagens[f] || 0;
      const rotulo = b.dataset.rotulo || b.textContent.trim();
      b.dataset.rotulo = rotulo;
      b.textContent = f === "todos" ? rotulo : `${rotulo} ${n}`;
      b.disabled = f !== "todos" && n === 0;
      b.setAttribute("aria-pressed", String(f === _filtroNotif));
    });
  }

  body.innerHTML = "";

  if (!items.length) {
    body.appendChild(
      Object.assign(document.createElement("div"), {
        className: "notif-empty",
        textContent: "Tudo em dia! Nenhum certificado novo, vencido ou a vencer.",
      })
    );
    return;
  }

  // Três seções: o que acabou de chegar, o que ainda dá para evitar, o passivo.
  const mostra = (t) => _filtroNotif === "todos" || _filtroNotif === t;
  const portal = items.filter((x) => x.tipo === "sistema");
  const novos = items.filter((x) => x.tipo === "novo");
  const expirando = items.filter((x) => x.tipo === "expiring");
  const vencidos = items.filter((x) => x.tipo === "expired");

  // Avisos do próprio portal (só o administrador recebe): antes de tudo.
  if (_filtroNotif === "todos" && portal.length) {
    body.appendChild(_criarSecaoNotificacoes("Portal", portal.length, portal));
  }
  if (mostra("novo") && novos.length) {
    body.appendChild(_criarSecaoNotificacoes("Novos", contagens.novo || novos.length, novos));
  }
  if (mostra("expiring") && expirando.length) {
    body.appendChild(_criarSecaoNotificacoes("Expirando", contagens.expiring || expirando.length, expirando));
  }
  if (mostra("expired") && vencidos.length) {
    body.appendChild(_criarSecaoNotificacoes("Vencidos", contagens.expired || vencidos.length, vencidos));
  }

  // Rodapé: o que não coube continua alcançável, em vez de sumir.
  if (data.truncado) {
    const rodape = document.createElement("div");
    rodape.className = "notif-footer";

    const txt = document.createElement("span");
    txt.textContent = `Mostrando ${data.exibidos} de ${data.total}`;

    const link = document.createElement("a");
    link.href = _filtroNotif === "expired" ? "/?status=vencidos" : "/";
    link.className = "notif-footer__link";
    link.textContent = "Ver lista completa";

    rodape.append(txt, link);
    body.appendChild(rodape);
  }
}

function _initFiltrosNotificacoes() {
  const filtros = document.getElementById("notif-filtros");
  if (!filtros) return;
  filtros.addEventListener("click", (e) => {
    const b = e.target.closest("[data-filtro]");
    if (!b || b.disabled) return;
    e.stopPropagation();
    _filtroNotif = b.dataset.filtro;
    // Refaz a busca com o filtro: a lista é cortada em 50 no servidor, e só
    // ele tem os 72 vencidos quando os 50 primeiros são novos e expirando.
    if (_ultimoPayloadNotif) _renderizarNotificacoes(_ultimoPayloadNotif);
    void fetchNotifications();
  });
}

async function fetchNotifications() {
  if (!temSessao()) return;
  const body = document.getElementById("notifications-body");
  if (!body) return;

  try {
    const url = "/api/colaborador/notificacoes" + (_filtroNotif !== "todos" ? "?tipo=" + encodeURIComponent(_filtroNotif) : "");
    const seq = ++_seqNotif;
    const r = await fetch(url, { headers: getHeaders() });
    if (seq !== _seqNotif) return; // outra busca saiu depois desta; a dela vale
    if (!r.ok) {
      if (r.status === 401) logout();
      // Sem isto, o badge mantinha a contagem antiga após uma falha.
      _aplicarBadgeNotificacoes(null);
      body.innerHTML = "";
      body.appendChild(
        Object.assign(document.createElement("div"), {
          className: "notif-error",
          textContent: "Não foi possível carregar os alertas.",
        })
      );
      return;
    }

    const data = await r.json();
    if (seq !== _seqNotif) return;
    _ultimoPayloadNotif = data;
    _aplicarBadgeNotificacoes(data);
    _renderizarNotificacoes(data);
  } catch (e) {
    console.error("Erro ao carregar notificações", e);
    _aplicarBadgeNotificacoes(null);
    body.innerHTML = "";
    body.appendChild(
      Object.assign(document.createElement("div"), {
        className: "notif-error",
        textContent: "Falha de conexão ao carregar os alertas.",
      })
    );
  }
}

function initNotifications() {
  if (document.getElementById("notifications-container")) return;
  if (!temSessao()) return;

  let bar = document.getElementById("topbar-actions");
  if (!bar) {
    const main = document.querySelector(".main-content");
    if (!main) return;
    bar = document.createElement("div");
    bar.id = "topbar-actions";
    bar.className = "topbar-actions";
    main.prepend(bar);
  }

  const container = document.createElement("div");
  container.id = "notifications-container";
  container.className = "notifications-container";
  container.innerHTML = `
    <button id="btn-notifications-toggle" type="button" class="sidebar-toggle-btn notifications-bell-btn" title="Alertas e notificações" aria-label="Alertas e notificações" aria-expanded="false" aria-haspopup="true" aria-controls="notifications-dropdown">
      <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor">
        <path stroke-linecap="round" stroke-linejoin="round" d="M14.857 17.082a23.848 23.848 0 005.454-1.31A8.967 8.967 0 0118 9.75v-.7V9A6 6 0 006 9v.75a8.967 8.967 0 01-2.312 6.022c1.733.64 3.56 1.085 5.455 1.31m5.714 0a24.255 24.255 0 01-5.714 0m5.714 0a3 3 0 11-5.714 0" />
      </svg>
      <span class="notification-badge ag-selo" id="notification-badge" style="display: none;">0</span>
    </button>
    <div class="notifications-dropdown" id="notifications-dropdown" style="display: none;">
      <div class="notifications-header">
        <h3>Notificações</h3>
        <button type="button" id="btn-notif-lidas" class="notif-lidas-btn" hidden>Li todos</button>
      </div>
      <div class="notif-filtros" id="notif-filtros" role="group" aria-label="Filtrar notificações" hidden>
        <button type="button" class="notif-filtro" data-filtro="todos" aria-pressed="true">Todos</button>
        <button type="button" class="notif-filtro" data-filtro="novo" aria-pressed="false">Novos</button>
        <button type="button" class="notif-filtro" data-filtro="expiring" aria-pressed="false">Expirando</button>
        <button type="button" class="notif-filtro" data-filtro="expired" aria-pressed="false">Vencidos</button>
      </div>
      <div class="notifications-body" id="notifications-body">
        <div class="notif-loading">Carregando...</div>
      </div>
    </div>
  `;

  // O tema só fica na barra do topo em tela sem a barra lateral; desde
  // 25/11/2026 ele mora no menu da conta, fora desta barra.
  const themeBtn = document.getElementById("btn-theme-toggle");
  if (themeBtn && themeBtn.parentNode === bar) {
    bar.insertBefore(container, themeBtn);
  } else {
    bar.appendChild(container);
  }

  const toggleBtn = document.getElementById("btn-notifications-toggle");
  const dropdown = document.getElementById("notifications-dropdown");

  /** Fonte única de verdade para abrir/fechar: mantém aria-expanded em sincronia. */
  function definirDropdownAberto(aberto, devolverFoco) {
    dropdown.style.display = aberto ? "block" : "none";
    toggleBtn.setAttribute("aria-expanded", String(aberto));
    if (aberto) {
      fetchNotifications();
    } else if (devolverFoco) {
      // Devolve o foco a quem abriu (04 §4) — sem isso, ao fechar com Esc o
      // foco ficaria no <body> e a navegação por teclado recomeçaria do topo.
      toggleBtn.focus();
    }
  }

  toggleBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    definirDropdownAberto(dropdown.style.display !== "block", false);
  });

  _initFiltrosNotificacoes();

  const btnLidas = document.getElementById("btn-notif-lidas");
  if (btnLidas) {
    btnLidas.addEventListener("click", (e) => {
      // O botão vive DENTRO do dropdown, que fecha ao clique de fora. Sem
      // isto, o clique borbulha e fecha o painel no mesmo gesto.
      e.stopPropagation();
      void marcarNotificacoesLidas();
    });
  }

  document.addEventListener("click", (e) => {
    if (!e.target.closest("#notifications-container") && dropdown.style.display === "block") {
      definirDropdownAberto(false, false);
    }
  });

  // Esc fecha e devolve o foco. Registrado aqui (e não no handler global de
  // teclado) porque só este escopo conhece o botão que abriu o painel.
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && dropdown.style.display === "block") {
      definirDropdownAberto(false, true);
    }
  });

  fetchNotifications();

  // Atualização automática a cada 60s, PAUSADA com a aba em segundo plano.
  // Antes o timer rodava para sempre: uma aba deixada aberta o dia inteiro
  // gerava ~480 requisições autenticadas que ninguém veria (08 §6).
  const INTERVALO_NOTIF = 60000;
  let timerNotif = setInterval(fetchNotifications, INTERVALO_NOTIF);

  document.addEventListener("visibilitychange", () => {
    clearInterval(timerNotif);
    if (document.visibilityState === "visible") {
      // Busca imediata ao voltar: o dado pode estar 1h desatualizado.
      fetchNotifications();
      timerNotif = setInterval(fetchNotifications, INTERVALO_NOTIF);
    }
  });
}

/**
 * Balão dos itens da sidebar recolhida (15/10/2026). O menu passou a rolar por
 * dentro, e a rolagem corta o ::after do [data-tooltip] que saía para a
 * direita. Aqui é um elemento só, preso ao <body> com position: fixed
 * (.cg-sidebar-dica, em style.css), posto ao lado do item em hover e em foco
 * por teclado, com o mesmo atraso de 180ms do DS. Só aparece com o rótulo
 * escondido (font-size 0: recolhida pelo botão ou entre 769 e 900px).
 */
function initSidebarDicas() {
  const nav = document.querySelector(".sidebar-nav");
  if (!nav || document.getElementById("cg-sidebar-dica")) return;
  const dica = document.createElement("div");
  dica.id = "cg-sidebar-dica";
  dica.className = "cg-sidebar-dica";
  dica.setAttribute("aria-hidden", "true"); // o item já tem aria-label
  dica.hidden = true;
  document.body.appendChild(dica);
  let timer = null;

  function esconder() {
    clearTimeout(timer);
    dica.hidden = true;
  }
  function mostrar(ev) {
    const a = ev.target.closest && ev.target.closest(".sidebar-nav a[data-tooltip]");
    if (!a) return;
    esconder();
    if (parseFloat(getComputedStyle(a).fontSize) > 0) return; // rótulo à vista
    timer = setTimeout(() => {
      const r = a.getBoundingClientRect();
      dica.textContent = a.dataset.tooltip;
      dica.style.left = `${Math.round(r.right + 8)}px`;
      dica.style.top = `${Math.round(r.top + r.height / 2)}px`;
      dica.hidden = false;
    }, 180);
  }
  nav.addEventListener("mouseover", mostrar);
  nav.addEventListener("focusin", (ev) => {
    if (ev.target.matches && ev.target.matches(":focus-visible")) mostrar(ev);
  });
  nav.addEventListener("mouseleave", esconder);
  nav.addEventListener("focusout", esconder);
  nav.addEventListener("scroll", esconder, { passive: true });
  window.addEventListener("resize", esconder);
}

// ─── Aviso do app autenticador (05/11/2026) ──────────────────────────────────
// Admin de domínio da Microsoft sem app autenticador fica sem entrada se a
// Microsoft cair. O servidor decide (`aviso_cadastrar_app`); aqui só se mostra,
// logo depois de entrar, em qualquer página, até a pessoa fechar ou cadastrar.
function avisarAppAutenticador() {
  if (localStorage.getItem("user_role") !== "admin" || window.location.pathname.startsWith("/login")) return;
  try { if (sessionStorage.getItem("cg_aviso_app")) return; } catch (_e) {}
  fetch("/api/users/me/app-autenticador", { headers: getHeaders() })
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => {
      if (!d || !d.aviso_cadastrar_app) return;
      const t = showToast("Cadastre o app autenticador: é a sua entrada se a Microsoft falhar.", "warning", 0);
      const b = document.createElement("button");
      b.type = "button";
      b.className = "ag-btn ag-btn--outline";
      b.dataset.action = "app-autenticador";
      b.textContent = "Cadastrar agora";
      b.addEventListener("click", () => removeToast(t));
      t.insertBefore(b, t.querySelector(".toast-close"));
      // Só some de vez quando a pessoa age: o limite de 3 toasts ou uma troca
      // de página não podem engolir o aviso.
      for (const el of t.querySelectorAll("button")) {
        el.addEventListener("click", () => { try { sessionStorage.setItem("cg_aviso_app", "1"); } catch (_e) {} });
      }
    })
    .catch(() => {});
}

// ─── Sua conta (25/11/2026) ───────────────────────────────────────────────────
// Botão no pé da barra lateral. Abre ao passar o mouse (CSS :hover), ao focar
// (:focus-within) e por clique/toque (classe is-aberto, para celular). Esc e
// clique fora fecham. Nome e foto vêm de /api/perfil.
function iniciaisDe(nome) {
  const partes = String(nome || "").trim().split(/\s+/).filter(Boolean);
  if (!partes.length) return "";
  const a = partes[0][0] || "";
  const b = partes.length > 1 ? partes[partes.length - 1][0] : "";
  return (a + b).toUpperCase();
}

function pintarConta(perfil) {
  const nomeEl = document.getElementById("conta-nome");
  const avatar = document.getElementById("conta-avatar");
  if (!nomeEl || !avatar || !perfil) return;
  const nome = String(perfil.nome || perfil.email || "Sua conta").trim();
  // Primeiro e último nome: o completo não cabe na barra.
  const partes = nome.split(/\s+/);
  nomeEl.textContent = partes.length > 2 ? partes[0] + " " + partes[partes.length - 1] : nome;
  const btn = document.getElementById("btn-conta");
  if (btn) btn.title = nome;
  if (perfil.foto_versao) {
    const img = document.createElement("img");
    img.alt = "";
    img.src = "/api/perfil/foto?v=" + encodeURIComponent(perfil.foto_versao);
    img.addEventListener("error", () => { avatar.textContent = iniciaisDe(nome); });
    avatar.replaceChildren(img);
  } else if (iniciaisDe(nome)) {
    avatar.textContent = iniciaisDe(nome);
  }
}

function initConta() {
  const caixa = document.getElementById("sidebar-conta");
  const btn = document.getElementById("btn-conta");
  if (!caixa || !btn || btn.dataset.ligado) return;
  btn.dataset.ligado = "1";
  const abrir = (sim) => {
    caixa.classList.toggle("is-aberto", sim);
    btn.setAttribute("aria-expanded", String(sim));
  };
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    abrir(!caixa.classList.contains("is-aberto"));
  });
  caixa.addEventListener("mouseenter", () => btn.setAttribute("aria-expanded", "true"));
  caixa.addEventListener("mouseleave", () => { if (!caixa.classList.contains("is-aberto")) btn.setAttribute("aria-expanded", "false"); });
  document.addEventListener("click", (e) => { if (!e.target.closest("#sidebar-conta")) abrir(false); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && caixa.contains(document.activeElement)) {
      abrir(false);
      btn.focus();
    }
  });
  if (!temSessao()) return;
  // Cache por e-mail: o nome aparece sem esperar a rede a cada página.
  const CHAVE = "cg_conta_cache";
  try {
    const c = JSON.parse(localStorage.getItem(CHAVE) || "null");
    if (c && c.email && c.email === localStorage.getItem("user_email")) pintarConta(c);
  } catch (_e) { /* cache ilegível: segue pela rede */ }
  fetch("/api/perfil", { headers: getHeaders() })
    .then((r) => (r.ok ? r.json() : null))
    .then((p) => {
      if (!p) return;
      pintarConta(p);
      try { localStorage.setItem(CHAVE, JSON.stringify(p)); } catch (_e) { /* sem storage */ }
    })
    .catch(() => {});
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => {
    initSidebarPorPapel();
    initSidebarToggle();
    initSidebarDicas();
    initThemeToggle();
    initConta();
    initNotifications();
    initRegioesRolaveis();
    _consumirToastPendente();
    avisarAppAutenticador();
  });
} else {
  initSidebarPorPapel();
  initSidebarToggle();
  initSidebarDicas();
  initThemeToggle();
  initConta();
  initNotifications();
  initRegioesRolaveis();
  _consumirToastPendente();
  avisarAppAutenticador();
}

// ─── Paginador reutilizável ───────────────────────────────────────────────────
/**
 * Uso:
 *   const pag = new Paginator({
 *     containerId : "pagination",   // id do <div> onde os botões aparecem
 *     infoId      : "pg-info",      // id do <p> com "Exibindo X–Y de Z"
 *     pageSize    : 20,
 *     scrollTarget: ".table-container", // seletor para scroll no topo ao mudar página
 *     onRender    : (fatia) => { /* renderiza só a fatia *\/ }
 *   });
 *   pag.set(todosOsItens);          // carrega/atualiza a lista
 *   pag.goto(1);                    // força ir para página 1
 */
class Paginator {
  constructor({ containerId, infoId, pageSize = 20, scrollTarget, onRender }) {
    this._cId    = containerId;
    this._iId    = infoId;
    this._size   = pageSize;
    this._scroll = scrollTarget;
    this._cb     = onRender;
    this._items  = [];
    this._page   = 1;
  }

  set(items) {
    this._items = items || [];
    this._page  = 1;
    this._render();
  }

  goto(pg) {
    const total = Math.max(1, Math.ceil(this._items.length / this._size));
    this._page  = Math.min(Math.max(1, pg), total);
    this._render();
    if (this._scroll) {
      const el = document.querySelector(this._scroll);
      if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  /** Retorna todos os itens (para exportação). */
  all() { return this._items; }

  _render() {
    const total   = this._items.length;
    const totalPg = Math.max(1, Math.ceil(total / this._size));
    if (this._page > totalPg) this._page = totalPg;

    const start = (this._page - 1) * this._size;
    const end   = Math.min(start + this._size, total);
    const slice = this._items.slice(start, end);

    // Chama o callback de renderização
    if (this._cb) this._cb(slice);

    // Info de registros
    const infoEl = document.getElementById(this._iId);
    if (infoEl) {
      infoEl.textContent = total === 0
        ? "Nenhum registro encontrado."
        : `Exibindo ${start + 1}–${end} de ${total} registro(s)`;
    }

    // Botões de navegação
    const cEl = document.getElementById(this._cId);
    if (!cEl) return;
    if (totalPg <= 1) { cEl.innerHTML = ""; return; }

    const W = 2;
    let pStart = Math.max(1, this._page - W);
    let pEnd   = Math.min(totalPg, this._page + W);
    if (pEnd - pStart < W * 2) {
      if (pStart === 1) pEnd = Math.min(totalPg, pStart + W * 2);
      else pStart = Math.max(1, pEnd - W * 2);
    }

    const p = this._page;
    let h = `<button data-pg="${p - 1}" ${p === 1 ? "disabled" : ""}>‹ Anterior</button>`;
    if (pStart > 1) {
      h += `<button data-pg="1">1</button>`;
      if (pStart > 2) h += `<button disabled>…</button>`;
    }
    for (let i = pStart; i <= pEnd; i++) {
      h += `<button data-pg="${i}" class="${i === p ? "active" : ""}">${i}</button>`;
    }
    if (pEnd < totalPg) {
      if (pEnd < totalPg - 1) h += `<button disabled>…</button>`;
      h += `<button data-pg="${totalPg}">${totalPg}</button>`;
    }
    h += `<button data-pg="${p + 1}" ${p === totalPg ? "disabled" : ""}>Próxima ›</button>`;
    cEl.innerHTML = h;

    // Delegação de eventos (um único listener)
    cEl.onclick = (ev) => {
      const btn = ev.target.closest("button[data-pg]");
      if (!btn || btn.disabled) return;
      this.goto(Number(btn.dataset.pg));
    };
  }
}

/* --- ATALHOS DE TECLADO E ACESSIBILIDADE (WCAG 2.2 AA) --- */
document.addEventListener('keydown', function(e) {
  // Atalho '/' para focar na caixa de busca rápida
  if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) {
    const searchInput = document.getElementById('busca-cert') || document.querySelector('input[type="search"]');
    if (searchInput) {
      e.preventDefault();
      searchInput.focus();
    }
  }

  // Tecla 'Escape' fecha modais ativos.
  // O painel de notificações NÃO é tratado aqui: initNotifications() registra o
  // próprio handler, que além de fechar devolve o foco ao botão que o abriu.
  if (e.key === 'Escape') {
    document.querySelectorAll('.modal, [role="dialog"]').forEach(modal => {
      if (modal.style.display !== 'none' && modal.classList.contains('active')) {
        modal.style.display = 'none';
        modal.classList.remove('active');
      }
    });
  }
});


/* ══════════════════════════════════════════════════════════════════════════
   Diálogos
   ══════════════════════════════════════════════════════════════════════════ */

/**
 * Substituto de `confirm()`, em `<dialog>` nativo.
 *
 * O `confirm()` do navegador trava a aba inteira, não aceita estilo, não diz
 * QUAL item está sendo afetado sem repetir tudo na mensagem, e em algumas
 * configurações o usuário pode marcar "não mostrar mais" e perder a pergunta.
 *
 * Devolve uma Promise<boolean>. Fechar no Esc ou no backdrop resolve `false` —
 * o padrão seguro: cancelar nunca deve ser mais difícil que confirmar.
 *
 * @param {{titulo:string, mensagem:string, textoConfirmar?:string,
 *          textoCancelar?:string, perigo?:boolean}} opcoes
 */
function confirmarAcao(opcoes) {
  const o = opcoes || {};
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "modal";

    const head = document.createElement("div");
    head.className = "modal__head";
    const h2 = document.createElement("h2");
    // `textContent`, nunca innerHTML: o título costuma carregar nome ou e-mail
    // vindos do servidor, que derivam do CN do certificado.
    h2.textContent = o.titulo || "Confirmar";
    head.appendChild(h2);

    const body = document.createElement("div");
    body.className = "modal__body";
    const p = document.createElement("p");
    p.style.margin = "0";
    p.textContent = o.mensagem || "";
    body.appendChild(p);

    const foot = document.createElement("div");
    foot.className = "modal__foot";
    const btnNao = document.createElement("button");
    btnNao.type = "button";
    btnNao.className = "btn-action";
    btnNao.textContent = o.textoCancelar || "Cancelar";
    const btnSim = document.createElement("button");
    btnSim.type = "button";
    btnSim.className = o.perigo ? "btn-action btn-danger" : "primary";
    btnSim.textContent = o.textoConfirmar || "Confirmar";
    foot.appendChild(btnNao);
    foot.appendChild(btnSim);

    dlg.appendChild(head);
    dlg.appendChild(body);
    dlg.appendChild(foot);
    document.body.appendChild(dlg);

    let resposta = false;
    btnSim.addEventListener("click", () => { resposta = true; dlg.close(); });
    btnNao.addEventListener("click", () => dlg.close());
    // Clique no backdrop: o alvo é o próprio <dialog> só quando o clique cai
    // fora do conteúdo, porque os filhos capturam o resto.
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
    dlg.addEventListener("close", () => {
      dlg.remove();
      resolve(resposta);
    });

    dlg.showModal();
    // Foco no cancelar, e não no confirmar: com o foco no botão de ação, um
    // Enter reflexo — de quem estava digitando — executaria a operação.
    btnNao.focus();
  });
}

/**
 * Abre um `<dialog class="modal">` que já existe no HTML da página.
 *
 * Existe para centralizar duas coisas que é fácil esquecer: fechar no clique
 * do backdrop (o `<dialog>` nativo NÃO faz isso sozinho) e devolver o foco a
 * quem abriu quando fecha — sem isso o foco volta para o começo da página e
 * quem navega por teclado se perde depois de cada edição.
 */
function abrirModal(id) {
  const dlg = document.getElementById(id);
  if (!dlg || typeof dlg.showModal !== "function") return null;
  const origem = document.activeElement;

  if (!dlg.dataset.ligado) {
    dlg.dataset.ligado = "1";
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
  }
  dlg.addEventListener("close", function devolveFoco() {
    dlg.removeEventListener("close", devolveFoco);
    if (origem && typeof origem.focus === "function") origem.focus();
  });

  dlg.showModal();
  return dlg;
}


// Páginas só do administrador declaram `data-so-admin="1"` no <body>. Um
// ponto só (revisão de 01/10/2026): Usuários e Configuração avisavam,
// Instalador expulsava sem aviso e Dashboard não tinha cerca nenhuma.
(function gateAdmin() {
  try {
    const body = document.body;
    if (!body || body.dataset.soAdmin !== "1") return;
    if (localStorage.getItem("user_role") === "admin") return;
    showToastAfterRedirect("Acesso restrito a administradores.", "warning");
    window.location.replace("/");
  } catch (_e) { /* sem storage: a API recusa de qualquer forma */ }
})();

// Fundo com parallax (05/11/2026): todas as telas que carregam este arquivo,
// ou seja, todas menos o login. O desenho e o movimento moram em
// fundo-parallax.js/.css; aqui só o carregamento, depois do resto da página.
(function carregarFundoParallax() {
  const s = document.createElement("script");
  s.src = "/static/fundo-parallax.js?v=fundo-escolha-2026-12-07b";
  document.body.appendChild(s);
})();

// Aviso de cookies (07/12/2026): o mesmo do login; some depois do "Entendi".
(function carregarAvisoCookies() {
  const s = document.createElement("script");
  s.src = "/static/aviso-cookies.js?v=2026-12-07";
  document.body.appendChild(s);
})();

// Abas em trilho (celular): a aba aberta pode nascer fora da faixa visível.
// Centraliza a selecionada ao carregar e a cada troca, só na horizontal.
(function abasTrilhoMostraSelecionada() {
  // No fim do trilho não há "mais" à direita: o esmaecido sai (is-fim).
  function marcaFim(trilho) {
    trilho.classList.toggle("is-fim", trilho.scrollLeft + trilho.clientWidth >= trilho.scrollWidth - 1);
  }
  function centra(trilho) {
    const aba = trilho.querySelector('[aria-selected="true"]');
    if (aba && trilho.scrollWidth > trilho.clientWidth) {
      const a = aba.getBoundingClientRect(), t = trilho.getBoundingClientRect();
      trilho.scrollLeft += (a.left + a.width / 2) - (t.left + t.width / 2);
    }
    marcaFim(trilho);
  }
  const trilhos = document.querySelectorAll(".ag-abas--trilho");
  trilhos.forEach((trilho) => {
    centra(trilho);
    trilho.addEventListener("click", () => requestAnimationFrame(() => centra(trilho)));
    trilho.addEventListener("scroll", () => marcaFim(trilho), { passive: true });
  });
  // A largura das abas muda depois: a fonte (Exo) termina de carregar e as
  // contagens ("Usuários (15)") chegam pela API.
  if (trilhos.length && "ResizeObserver" in window) {
    trilhos.forEach((trilho) => {
      const ro = new ResizeObserver(() => centra(trilho));
      [...trilho.children].forEach((aba) => ro.observe(aba));
    });
  }
})();
