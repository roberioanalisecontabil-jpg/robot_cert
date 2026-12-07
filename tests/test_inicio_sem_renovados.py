"""O Início não lista o certificado vencido de quem já renovou.

Relatado pelo Robério em 07/12/2026: a planilha exportada do Início trazia o
certificado vencido de um CNPJ que já tinha o novo. Medido em produção no mesmo
dia: 56 arquivos vencidos de documentos com certificado mais novo, em 578.

O fluxo normal produz os dois arquivos (o novo na pasta de trabalho, o antigo
movido para a de vencidos), e cada arquivo é uma linha do Início. A regra
"renovado mostra o válido" já valia no Acompanhamento, nos Vencidos e no sino
(um item por documento); faltava aqui. O SIEG já marca o antigo como
`substituido` quando o novo entra.

Invariantes:

1. **Só sai o VENCIDO com um mais novo do mesmo documento.** Dois válidos do
   mesmo CNPJ continuam os dois: ambos instalam.
2. **OPT-IN**, como `ocultar_ilegiveis`: o mesmo endpoint atende a Custódia,
   o diagnóstico e as chaves de API, que precisam do arquivo antigo.
3. **Antes de contar e paginar**, e decidido sobre o acervo inteiro: com o
   filtro "vencidos" o novo não está na lista filtrada, e o antigo continua
   sendo de quem renovou.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app import auth
import app.main as m
import app.rotas.certificados as cert


def _admin() -> dict:
    return {"Authorization": f"Bearer {auth.create_access_token({'sub': 'admin@x.com', 'role': 'admin'})}"}


def _cert(nome: str, doc: str, status: str, dias: int) -> dict:
    venc = datetime.now(timezone.utc) + timedelta(days=dias)
    return {
        "nome": nome,
        "display_name": nome,
        "status": status,
        "not_after": venc.isoformat(),
        "fingerprint_sha256": f"fp-{nome}-{dias}",
        "documento_numero": doc,
        "documento_formatado": doc,
        "file_name": f"{nome}_{dias}.pfx",
    }


RENOVOU = "11111111000111"
SO_VENCIDO = "22222222000122"
DOIS_VALIDOS = "33333333000133"


@pytest.fixture
def acervo(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    itens = [
        _cert("RENOVOU", RENOVOU, "ok", 300),
        _cert("RENOVOU", RENOVOU, "expirado", -20),
        _cert("SO VENCIDO", SO_VENCIDO, "expirado", -5),
        _cert("DOIS VALIDOS", DOIS_VALIDOS, "ok", 400),
        _cert("DOIS VALIDOS", DOIS_VALIDOS, "ok", 60),
    ]
    monkeypatch.setattr(cert, "_list_certificados_payload", lambda *a, **k: {"itens": list(itens)})
    return itens


def _lista(q: str) -> dict:
    r = TestClient(m.app).get("/api/certificados?" + q, headers=_admin())
    assert r.status_code == 200, r.text
    return r.json()


def _pares(d: dict) -> set:
    return {(it["documento_numero"], it["status"]) for it in d["itens"]}


def test_exportacao_sem_o_vencido_de_quem_renovou(acervo) -> None:
    d = _lista("todas_filtradas=true&ocultar_renovados=true")
    assert len(d["itens"]) == 4
    assert (RENOVOU, "expirado") not in _pares(d)
    assert (RENOVOU, "ok") in _pares(d)
    assert (SO_VENCIDO, "expirado") in _pares(d), "vencido sem renovação continua: é o que pede ação"


def test_dois_validos_do_mesmo_documento_ficam(acervo) -> None:
    d = _lista("todas_filtradas=true&ocultar_renovados=true")
    assert sum(1 for it in d["itens"] if it["documento_numero"] == DOIS_VALIDOS) == 2


def test_filtro_vencidos_tambem_nao_traz_o_renovado(acervo) -> None:
    """O novo não passa no filtro "vencidos"; a decisão é sobre o acervo inteiro."""
    d = _lista("pagina=1&por_pagina=50&filtro_status=vencidos&ocultar_renovados=true")
    assert _pares(d) == {(SO_VENCIDO, "expirado")}
    assert d["paginacao"]["total_itens"] == 1


def test_contagem_e_paginacao_ja_sem_o_renovado(acervo) -> None:
    d = _lista("pagina=1&por_pagina=50&ocultar_renovados=true")
    assert d["paginacao"]["total_itens"] == 4
    assert len(d["itens"]) == 4


def test_sem_o_parametro_nada_muda(acervo) -> None:
    """Custódia, diagnóstico e chaves de API continuam vendo todo arquivo."""
    d = _lista("todas_filtradas=true")
    assert len(d["itens"]) == 5


def test_o_inicio_pede_nas_duas_chamadas() -> None:
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "templates" / "index.html").read_text(encoding="utf-8")
    assert html.count('ocultar_renovados: "true"') == 2, "lista e exportação"
