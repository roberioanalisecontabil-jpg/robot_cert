/**
 * Aviso de cookies (07/12/2026). O CertGuard só usa cookies estritamente
 * necessários, então é aviso e não pedido de consentimento: um botão,
 * "Entendi", e o link para /privacidade. Volta a aparecer quando VERSAO muda
 * (a data do aviso em templates/privacidade.html). Carregado pelo login e
 * por ui-common.js.
 */
(function () {
  const CHAVE = "cg_aviso_cookies";
  const VERSAO = "2026-12-07";
  if (window.cgAvisoCookies || location.pathname === "/privacidade") return;
  window.cgAvisoCookies = true;
  try { if (localStorage.getItem(CHAVE) === VERSAO) return; } catch (_e) { /* sem storage: mostra */ }

  function mostrar() {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "/static/aviso-cookies.css?v=2026-12-07";
    document.head.appendChild(link);

    const caixa = document.createElement("section");
    caixa.className = "cg-cookies";
    caixa.setAttribute("aria-label", "Aviso de cookies");
    caixa.innerHTML =
      '<p>Usamos só cookies necessários para manter você conectado com segurança. ' +
      'Nada de propaganda ou rastreamento. <a href="/privacidade#cookies">Privacidade e cookies</a></p>' +
      '<button type="button">Entendi</button>';
    caixa.querySelector("button").addEventListener("click", function () {
      try { localStorage.setItem(CHAVE, VERSAO); } catch (_e) { /* vale só nesta tela */ }
      caixa.remove();
    });
    document.body.appendChild(caixa);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mostrar);
  else mostrar();
})();
