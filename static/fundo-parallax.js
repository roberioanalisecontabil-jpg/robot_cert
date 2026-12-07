/**
 * Fundo da janela (05/11/2026; escolha da pessoa desde 07/12/2026).
 * Cinco opções no menu da conta, abaixo do Tema: Limpo (padrão), Montanhas,
 * Céu estrelado, Prédios e Mar. A escolha fica no navegador (`cg_fundo`).
 * Toda cena usa a mesma receita: planos no pé da janela, o de longe mais
 * claro e mais lento, o de perto mais escuro e mais rápido (perspectiva
 * atmosférica). Carregado por ui-common.js, logo nunca no login. Custo: um
 * listener passivo + um requestAnimationFrame por quadro rolado, só `transform`.
 */
(function () {
  if (window.cgFundo) return;

  const CHAVE = "cg_fundo";
  const OPCOES = [
    ["limpo", "Limpo"],
    ["montanhas", "Montanhas"],
    ["estrelado", "Céu estrelado"],
    ["predios", "Prédios"],
    ["mar", "Mar"],
  ];

  const link = document.createElement("link");
  link.rel = "stylesheet";
  link.href = "/static/fundo-parallax.css?v=fundo-escolha-2026-12-07";
  document.head.appendChild(link);

  // Sorteio com semente fixa: a paisagem é a mesma em toda tela e recarga.
  function sorteio(semente) {
    return function () {
      semente = (semente + 0x6D2B79F5) | 0;
      let t = Math.imul(semente ^ (semente >>> 15), 1 | semente);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function svg(alto, corpo) {
    return '<svg viewBox="0 0 1600 ' + alto + '" preserveAspectRatio="xMidYMax slice">' + corpo + "</svg>";
  }

  // Crista = soma de senoides com fases sorteadas + ruído (aspereza 0 = onda lisa).
  function serra(semente, alto, base, amplitude, aspereza, freqs) {
    const r = sorteio(semente);
    const ondas = (freqs || [1, 2.3, 5.1, 11]).map(function (f) {
      return { f: f, fase: r() * Math.PI * 2, peso: 1 / f };
    });
    let d = "M0 " + alto;
    for (let x = 0; x <= 1600; x += 16) {
      let y = 0;
      for (const o of ondas) y += Math.sin(x / 1600 * Math.PI * 2 * o.f + o.fase) * o.peso;
      y = base - y * amplitude - (r() - 0.5) * aspereza;
      d += "L" + x + " " + y.toFixed(1);
    }
    return svg(alto, '<path d="' + d + "L1600 " + alto + 'Z"/>');
  }

  // Linha de prédios: larguras e alturas sorteadas; janelas acesas só no escuro.
  function predios(semente, alto, min, max, janelas) {
    const r = sorteio(semente);
    let corpo = "", luzes = "";
    for (let x = -10; x < 1600;) {
      const w = 34 + Math.floor(r() * 70);
      const h = min + Math.floor(r() * (max - min));
      const y = alto - h;
      corpo += '<rect x="' + x + '" y="' + y + '" width="' + w + '" height="' + h + '"/>';
      if (r() < 0.25) corpo += '<rect x="' + (x + w / 2 - 1) + '" y="' + (y - 18) + '" width="2" height="18"/>';
      if (janelas) {
        for (let jy = y + 10; jy < alto - 12; jy += 14) {
          for (let jx = x + 6; jx < x + w - 8; jx += 10) {
            if (r() < 0.07) luzes += '<rect x="' + jx + '" y="' + jy + '" width="4" height="6"/>';
          }
        }
      }
      x += w + Math.floor(r() * 6);
    }
    return svg(alto, corpo + (luzes ? '<g class="cg-fundo__janelas">' + luzes + "</g>" : ""));
  }

  // Estrelas: três camadas de pontos; poucas cintilam.
  function estrelas(semente, n, raio) {
    const r = sorteio(semente);
    let c = "";
    for (let i = 0; i < n; i++) {
      const pisca = r() < 0.12 ? ' class="cg-fundo__pisca" style="animation-delay:' + (r() * 6).toFixed(1) + 's"' : "";
      c += '<circle cx="' + (r() * 1600).toFixed(0) + '" cy="' + (r() * 900).toFixed(0) + '" r="' + (raio * (0.5 + r())).toFixed(2) + '"' + pisca + "/>";
    }
    return '<svg viewBox="0 0 1600 900" preserveAspectRatio="xMidYMid slice">' + c + "</svg>";
  }

  function plano(classe, vel, conteudo) {
    return '<div class="cg-fundo__plano ' + classe + '" data-vel="' + vel + '">' + conteudo + "</div>";
  }

  const CENAS = {
    montanhas: function () {
      return '<i class="cg-fundo__astro" data-vel="0.01"></i>' +
        plano("cg-fundo__p4", 0.015, serra(5, 400, 170, 70, 6)) +
        plano("cg-fundo__p3", 0.04, serra(17, 340, 170, 60, 8)) +
        plano("cg-fundo__p2", 0.075, serra(29, 280, 150, 55, 10)) +
        plano("cg-fundo__p1", 0.12, serra(41, 200, 110, 45, 12));
    },
    estrelado: function () {
      return plano("cg-fundo__ceu cg-fundo__ceu--3", 0.01, estrelas(7, 160, 0.9)) +
        plano("cg-fundo__ceu cg-fundo__ceu--2", 0.03, estrelas(19, 70, 1.3)) +
        plano("cg-fundo__ceu cg-fundo__ceu--1", 0.06, estrelas(31, 22, 1.9)) +
        plano("cg-fundo__p2", 0.075, serra(53, 200, 120, 20, 2, [1, 2.7])) +
        plano("cg-fundo__p1", 0.12, serra(67, 120, 80, 14, 1, [1.4, 3.1]));
    },
    predios: function () {
      return plano("cg-fundo__p4", 0.015, predios(11, 420, 150, 380, false)) +
        plano("cg-fundo__p3", 0.04, predios(23, 340, 110, 300, false)) +
        plano("cg-fundo__p2", 0.075, predios(37, 260, 70, 230, true)) +
        plano("cg-fundo__p1", 0.12, predios(43, 150, 30, 130, true));
    },
    mar: function () {
      return '<i class="cg-fundo__astro cg-fundo__astro--horizonte" data-vel="0.01"></i>' +
        plano("cg-fundo__p4", 0.015, serra(3, 300, 150, 14, 0, [1, 2])) +
        plano("cg-fundo__p3", 0.04, serra(13, 240, 120, 18, 0, [1.5, 3])) +
        plano("cg-fundo__p2", 0.075, serra(27, 180, 90, 22, 0, [2, 4.5])) +
        plano("cg-fundo__p1", 0.12, serra(39, 110, 55, 16, 0, [2.5, 6]));
    },
  };

  function lida() {
    let v = "";
    try { v = localStorage.getItem(CHAVE) || ""; } catch (_e) { /* sem storage */ }
    return Object.prototype.hasOwnProperty.call(CENAS, v) ? v : "limpo";
  }

  const reduz = window.matchMedia("(prefers-reduced-motion: reduce)");
  let fundo = null, planos = [], pedido = 0;

  function aplicar() {
    pedido = 0;
    // a paisagem afunda com a rolagem; teto para não sumir em página longa
    const y = reduz.matches ? 0 : Math.min(window.scrollY, 1200);
    for (const p of planos) p.style.transform = "translate3d(0," + (y * p.dataset.vel).toFixed(1) + "px,0)";
  }

  function desenhar(chave) {
    if (fundo) { fundo.remove(); fundo = null; planos = []; }
    document.documentElement.dataset.fundo = chave;
    if (chave === "limpo") return;
    fundo = document.createElement("div");
    fundo.className = "cg-fundo cg-fundo--" + chave;
    fundo.setAttribute("aria-hidden", "true");
    fundo.innerHTML = CENAS[chave]();
    document.body.prepend(fundo);
    planos = Array.from(fundo.querySelectorAll("[data-vel]"));
    aplicar();
  }

  window.addEventListener("scroll", function () {
    if (planos.length && !pedido) pedido = requestAnimationFrame(aplicar);
  }, { passive: true });
  reduz.addEventListener("change", aplicar);

  // Amostras no menu da conta (#fundo-opcoes, em _sidebar.html).
  function marcar(chave) {
    // Um só ponto de Tab no grupo (o marcado); as setas andam entre eles.
    document.querySelectorAll("#fundo-opcoes [data-fundo]").forEach(function (b) {
      b.setAttribute("aria-checked", String(b.dataset.fundo === chave));
      b.tabIndex = b.dataset.fundo === chave ? 0 : -1;
    });
    const nome = document.getElementById("fundo-nome");
    if (nome) nome.textContent = (OPCOES.find(function (o) { return o[0] === chave; }) || OPCOES[0])[1];
  }

  function definir(chave) {
    if (chave !== "limpo" && !Object.prototype.hasOwnProperty.call(CENAS, chave)) chave = "limpo";
    try { localStorage.setItem(CHAVE, chave); } catch (_e) { /* sem storage: vale só nesta tela */ }
    desenhar(chave);
    marcar(chave);
  }

  const caixa = document.getElementById("fundo-opcoes");
  if (caixa) {
    caixa.addEventListener("click", function (e) {
      const b = e.target.closest("[data-fundo]");
      if (!b) return;
      definir(b.dataset.fundo);
    });
    // Setas trocam entre as amostras, como num grupo de rádio.
    caixa.addEventListener("keydown", function (e) {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      const bs = Array.from(caixa.querySelectorAll("[data-fundo]"));
      const i = bs.indexOf(document.activeElement);
      if (i < 0) return;
      e.preventDefault();
      const prox = bs[(i + (e.key === "ArrowRight" ? 1 : bs.length - 1)) % bs.length];
      prox.focus();
      definir(prox.dataset.fundo);
    });
  }

  window.cgFundo = { definir: definir, atual: lida, opcoes: OPCOES };
  desenhar(lida());
  marcar(lida());
})();
