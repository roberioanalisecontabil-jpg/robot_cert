"""Privacidade e cookies (07/12/2026): página pública + aviso de cookies."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import auth, login_codigo, sessao_cookie
from app.rotas import microsoft

RAIZ = Path(__file__).resolve().parent.parent


def _ler(rel: str) -> str:
    return (RAIZ / rel).read_text(encoding="utf-8")


def test_pagina_abre_sem_login(client: TestClient) -> None:
    r = client.get("/privacidade", follow_redirects=False)
    assert r.status_code == 200
    assert "/privacidade" not in sessao_cookie.PAGINAS
    assert "Privacidade e cookies" in r.text


def test_pagina_lista_todos_os_cookies_do_portal(client: TestClient) -> None:
    html = client.get("/privacidade").text
    for nome in (sessao_cookie.COOKIE_SESSAO, sessao_cookie.COOKIE_CSRF,
                 login_codigo.COOKIE_CONFIA, microsoft.COOKIE):
        assert f"<code>{nome}</code>" in html


def test_duracoes_da_tabela_batem_com_o_codigo() -> None:
    html = _ler("templates/privacidade.html")
    assert login_codigo.VALIDADE_CONFIANCA.days == 7 and "<td>7 dias</td>" in html
    assert microsoft.VALIDADE_S == 600 and "<td>10 minutos</td>" in html
    assert auth.ACCESS_TOKEN_EXPIRE_MINUTES <= 24 * 60 and "no máximo 24 horas" in html


def test_nenhum_set_cookie_fora_da_tabela() -> None:
    # Cookie novo no código sem linha na tabela da política falha aqui.
    nomes = set()
    for arq in (RAIZ / "app").rglob("*.py"):
        texto = arq.read_text(encoding="utf-8")
        achados = re.findall(r"set_cookie\(\s*([A-Z_]+)\s*,", texto)
        # Todo set_cookie precisa ter uma constante como nome, senão escapa daqui.
        assert len(achados) == texto.count("set_cookie("), arq
        nomes.update(achados)
    assert nomes == {"COOKIE_SESSAO", "COOKIE_CSRF", "COOKIE_CONFIA", "COOKIE"}


def test_versao_do_aviso_e_a_data_da_politica() -> None:
    js = _ler("static/aviso-cookies.js")
    versao = re.search(r'VERSAO = "(\d{4})-(\d{2})-(\d{2})"', js)
    assert versao
    a, m, d = versao.groups()
    assert f"Em vigor desde {d}/{m}/{a}" in _ler("templates/privacidade.html")


def test_aviso_carrega_no_login_e_nas_telas_com_ui_common() -> None:
    assert "/static/aviso-cookies.js?v=" in _ler("templates/login.html")
    assert "/static/aviso-cookies.js?v=" in _ler("static/ui-common.js")
    assert 'href="/privacidade"' in _ler("templates/login.html")
    assert 'href="/privacidade"' in _ler("templates/_sidebar.html")
