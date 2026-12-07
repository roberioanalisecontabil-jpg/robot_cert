"""Fundo com parallax (Montanhas, 05/11/2026): todas as telas menos o login."""
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def _ler(rel: str) -> str:
    return (RAIZ / rel).read_text(encoding="utf-8")


def test_ui_common_carrega_o_fundo():
    assert "/static/fundo-parallax.js?v=" in _ler("static/ui-common.js")


def test_login_nao_carrega_o_fundo():
    login = _ler("templates/login.html")
    assert "ui-common.js" not in login and "fundo-parallax" not in login


def test_fundo_nao_recebe_clique_e_respeita_movimento_reduzido():
    css = _ler("static/fundo-parallax.css")
    assert "pointer-events: none" in css and "prefers-reduced-motion" in css
    assert "prefers-reduced-motion" in _ler("static/fundo-parallax.js")


def test_sem_sol_no_claro():
    css = _ler("static/fundo-parallax.css")
    claro = css.split("html.dark .cg-fundo")[0]
    assert "--fundo-astro: transparent" in claro


# ── Escolha do fundo (07/12/2026) ─────────────────────────────────────────

def test_cinco_fundos_e_limpo_e_o_padrao():
    js = _ler("static/fundo-parallax.js")
    for chave in ("limpo", "montanhas", "estrelado", "predios", "mar"):
        assert f'"{chave}"' in js
    assert 'return Object.prototype.hasOwnProperty.call(CENAS, v) ? v : "limpo";' in js


def test_menu_da_conta_tem_o_fundo_abaixo_do_tema():
    html = _ler("templates/_sidebar.html")
    assert html.index('id="btn-theme-toggle"') < html.index('id="fundo-opcoes"') < html.index('data-action="app-autenticador"')
    assert html.count('role="menuitemradio"') == 5
