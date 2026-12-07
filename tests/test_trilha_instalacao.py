"""Trilha de instalação agrupada por token.

A lista plana mostrava eventos soltos em ordem cronológica. O que importa é
**onde a cadeia quebrou**, e os números reais de produção explicam por quê:

    SOLICITADO 9  →  REDIMIDO 8  →  CONCLUIDO 2
                                    ERRO      6

Lidos em fila são 25 linhas sem forma. Agrupados, são dez tentativas das quais
seis morreram no mesmo ponto (`REDIMIDO`) e pela mesma causa — que foi como se
descobriu que a senha estava ausente no cofre. E, depois que o cofre foi
repovoado em 15/08, as três tentativas seguintes concluíram.

O teste `test_causa_unica_aparece_no_resumo` é o que guarda esse valor: contar
motivos é o que transforma "seis falhas" em "um problema".
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest
from fastapi.testclient import TestClient

from app import auth
import app.cert_installer as ci


class _Resultado:
    def __init__(self, data: List[Dict[str, Any]]) -> None:
        self.data = data


class _Query:
    def __init__(self, linhas: List[Dict[str, Any]], banco: "_Fake") -> None:
        self._l, self._b = linhas, banco
        self._desde: Optional[str] = None
        self._limite: Optional[int] = None
        self._eq: Dict[str, Any] = {}

    def select(self, *_c: str) -> "_Query":
        return self

    def gte(self, coluna: str, valor: str) -> "_Query":
        assert coluna == "created_at"
        self._desde = valor
        return self

    def eq(self, coluna: str, valor: Any) -> "_Query":
        # 21/11/2026: o filtro por pessoa foi para o banco (antes do limite).
        self._eq[coluna] = valor
        return self

    def order(self, _c: str, desc: bool = False) -> "_Query":
        self._desc = desc
        return self

    def limit(self, n: int) -> "_Query":
        self._limite = n
        return self

    def execute(self) -> _Resultado:
        if self._b.quebrado:
            raise RuntimeError("banco fora do ar")
        linhas = [r for r in self._l if (not self._desde or r["created_at"] >= self._desde)
                  and all(r.get(c) == v for c, v in self._eq.items())]
        linhas.sort(key=lambda r: r["created_at"], reverse=True)
        if self._limite:
            linhas = linhas[: self._limite]
        return _Resultado([dict(r) for r in linhas])


class _Fake:
    def __init__(self, linhas: List[Dict[str, Any]]) -> None:
        self.linhas = linhas
        self.quebrado = False

    def table(self, nome: str) -> _Query:
        assert nome == "install_log"
        return _Query(self.linhas, self)


AGORA = datetime(2026, 8, 15, 20, 0, tzinfo=timezone.utc)


def _ev(token: str, evento: str, minutos_atras: int, *, status=None, detail=None,
        email="roberio@x.com", maquina="download-avulso", cert="c1") -> dict:
    return {
        "id": f"{token}-{evento}",
        "token_id": token,
        "event": evento,
        "status": status,
        "detail": detail,
        "user_email": email,
        "target_machine": maquina,
        "client_ip": "10.0.0.1",
        "certificate_id": cert,
        "created_at": (AGORA - timedelta(minutes=minutos_atras)).isoformat(),
    }


SENHA_AUSENTE = "Senha ausente no cofre; reenvie o certificado pelo agente."


@pytest.fixture
def banco(monkeypatch: pytest.MonkeyPatch) -> _Fake:
    """Reproduz a forma dos dados reais: falhas antigas, sucessos recentes."""
    linhas = []
    # Três tentativas que falharam no mesmo ponto, pela mesma causa.
    for i, tok in enumerate(["t-falha-1", "t-falha-2", "t-falha-3"]):
        base = 2000 + i * 100
        linhas += [
            _ev(tok, "SOLICITADO", base),
            _ev(tok, "REDIMIDO", base - 1),
            _ev(tok, "ERRO", base - 2, status="FALHA", detail=SENHA_AUSENTE),
        ]
    # Uma concluída.
    linhas += [
        _ev("t-ok", "SOLICITADO", 60),
        _ev("t-ok", "REDIMIDO", 59),
        _ev("t-ok", "CONCLUIDO", 58, status="OK"),
    ]
    # Uma que parou no pedido — nem falhou, nem concluiu.
    linhas += [_ev("t-parada", "SOLICITADO", 30, email="outro@x.com")]

    fake = _Fake(linhas)
    monkeypatch.setattr(ci, "_banco", lambda: fake)
    return fake


def _admin() -> dict:
    return {"Authorization": f"Bearer {auth.create_access_token({'sub': 'admin@x.com', 'role': 'admin'})}"}


# ──────────────────────────────────────────────────────────────────────────
# 1. Agrupar por tentativa, não por evento
# ──────────────────────────────────────────────────────────────────────────

def test_uma_linha_por_tentativa(banco: _Fake) -> None:
    """Treze eventos soltos viram cinco tentativas legíveis."""
    cadeias = ci.cadeias_de_instalacao()
    assert len(banco.linhas) == 13
    assert len(cadeias) == 5


def test_desfecho_de_cada_cadeia(banco: _Fake) -> None:
    por_token = {c["token_id"]: c for c in ci.cadeias_de_instalacao()}
    assert por_token["t-ok"]["desfecho"] == "concluido"
    assert por_token["t-falha-1"]["desfecho"] == "falhou"
    assert por_token["t-parada"]["desfecho"] == "incompleto"


def test_diz_onde_a_cadeia_parou(banco: _Fake) -> None:
    """
    É a informação que a lista plana não dava. Saber que parou em REDIMIDO
    aponta para o resgate do token, não para o pedido nem para a instalação.
    """
    por_token = {c["token_id"]: c for c in ci.cadeias_de_instalacao()}
    assert por_token["t-falha-1"]["parou_em"] == "REDIMIDO"
    assert por_token["t-parada"]["parou_em"] == "SOLICITADO"
    assert por_token["t-ok"]["parou_em"] is None, "quem concluiu não parou em lugar nenhum"


def test_eventos_ficam_em_ordem_cronologica(banco: _Fake) -> None:
    """A consulta vem decrescente; a cadeia só faz sentido lida do começo."""
    cadeia = next(c for c in ci.cadeias_de_instalacao() if c["token_id"] == "t-ok")
    assert [e["event"] for e in cadeia["eventos"]] == ["SOLICITADO", "REDIMIDO", "CONCLUIDO"]


def test_eventos_sem_token_nao_somem_nem_se_fundem(banco: _Fake) -> None:
    """
    Falha antes de o token nascer é rara, mas some numa agregação ingênua — e é
    exatamente o tipo de evento que interessa numa investigação.

    E cada um vira uma cadeia própria. Agrupá-los juntos só porque nenhum tem
    token inventaria uma tentativa que nunca existiu: dois erros de dias
    diferentes apareceriam como uma cadeia só, com dois motivos, sugerindo uma
    sequência que não houve.
    """
    for i, quando in enumerate((10, 500)):
        orfao = _ev(f"x{i}", "ERRO", quando, status="FALHA", detail=f"explodiu antes do token {i}")
        orfao["token_id"] = None
        orfao["id"] = f"orfao-{i}"
        banco.linhas.append(orfao)

    orfas = [c for c in ci.cadeias_de_instalacao() if c["token_id"] is None]
    assert len(orfas) == 2, "órfãos distintos não podem virar uma cadeia só"
    assert all(len(c["eventos"]) == 1 for c in orfas)


# ──────────────────────────────────────────────────────────────────────────
# 2. O resumo — contar motivos é o que transforma falhas em problema
# ──────────────────────────────────────────────────────────────────────────

def test_funil_e_taxa_de_conclusao(banco: _Fake) -> None:
    r = ci.resumo_das_cadeias(ci.cadeias_de_instalacao())
    assert r["total"] == 5
    assert r["concluidas"] == 1
    assert r["falhadas"] == 3
    assert r["incompletas"] == 1
    assert r["taxa_conclusao"] == 20


def test_causa_unica_aparece_no_resumo(banco: _Fake) -> None:
    """
    O teste que guarda o valor da etapa.

    Em produção, as seis falhas registradas tinham a MESMA causa. Em lista
    plana isso é invisível; contando os motivos, vira uma linha que aponta
    direto para o conserto.
    """
    r = ci.resumo_das_cadeias(ci.cadeias_de_instalacao())
    assert r["causas"] == {SENHA_AUSENTE: 3}


def test_resumo_de_periodo_vazio_nao_quebra() -> None:
    assert ci.resumo_das_cadeias([])["taxa_conclusao"] is None


# ──────────────────────────────────────────────────────────────────────────
# 3. Filtros
# ──────────────────────────────────────────────────────────────────────────

def test_filtro_de_periodo_corta_no_banco(banco: _Fake) -> None:
    recentes = ci.cadeias_de_instalacao(desde=(AGORA - timedelta(hours=2)).isoformat())
    assert {c["token_id"] for c in recentes} == {"t-ok", "t-parada"}


def test_filtro_por_usuario(banco: _Fake) -> None:
    r = ci.cadeias_de_instalacao(user_email="outro@x.com")
    assert [c["token_id"] for c in r] == ["t-parada"]


def test_filtro_so_falhas(banco: _Fake) -> None:
    r = ci.cadeias_de_instalacao(apenas_com_falha=True)
    assert {c["desfecho"] for c in r} == {"falhou"}
    assert len(r) == 3


def test_falha_de_banco_devolve_vazio_em_vez_de_levantar(banco: _Fake) -> None:
    """
    A trilha é diagnóstico: ela cair leva junto a única visão do problema que
    se está investigando.
    """
    banco.quebrado = True
    assert ci.cadeias_de_instalacao() == []


# ──────────────────────────────────────────────────────────────────────────
# 4. Rota
# ──────────────────────────────────────────────────────────────────────────

def test_rota_devolve_resumo_e_cadeias(client: TestClient, banco: _Fake) -> None:
    r = client.get("/api/cert-installer/trilha?dias=365", headers=_admin())
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["resumo"]["total"] == 5
    assert len(d["cadeias"]) == 5


def test_trilha_e_de_admin(client: TestClient, banco: _Fake) -> None:
    """Expõe e-mail, IP e máquina de quem instalou."""
    for papel in ("user", "gestor"):
        h = {"Authorization": f"Bearer {auth.create_access_token({'sub': 'x@x.com', 'role': papel})}"}
        assert client.get("/api/cert-installer/trilha", headers=h).status_code == 403


# ──────────────────────────────────────────────────────────────────────────
# 5. A operação saiu do instalador e tem destino no Início
# ──────────────────────────────────────────────────────────────────────────

def _html(rota: str) -> str:
    from fastapi.testclient import TestClient as TC
    import app.config as cfg
    cfg.API_KEY = ""
    from app.main import app
    return TC(app).get(rota).text


def test_instalador_nao_instala_mais() -> None:
    """
    A página virou configuração e diagnóstico. Deixar a tabela de operação lá
    daria dois lugares para fazer a mesma coisa, com regras diferentes — e só
    o Início conhece carteira.
    """
    html = _html("/instalador")
    assert "tblAvailableCerts" not in html
    assert "btnPrepareInstall" not in html
    assert "Para instalar um certificado, use o" in html


def test_instalar_em_estacao_e_o_unico_caminho() -> None:
    """
    Até 23/08/2026 este teste afirmava o CONTRÁRIO: que `/prepare` não devia
    existir.

    A regra de 16/08 era "no modelo do cliente o operador baixa o .exe e instala
    na própria máquina, e instalar via agente não tem uso" — e a conclusão dali
    era correta: endpoint que entrega chave privada sem ninguém usar é
    superfície de ataque sem contrapartida.

    **A premissa era o USO, não a arquitetura.** Ela caiu quando o agente do
    INVENT, que já mora nas estações dos colaboradores, passou a ser quem
    instala. A rota voltou por decisão do dono do projeto — e agora tem quem a
    use.

    O que este teste guarda hoje são as duas coisas que sobreviveram à reversão:

    1. O instalador avulso **fica**. Máquina sem agente não recebe comando, e
       ele é como o agente chega na primeira vez; removê-lo tiraria a saída de
       quem não é da frota.
    2. A rota nova não pode ser usada por acidente: sem bandeja autorizada
       na máquina de destino, ela recusa antes de emitir token — senão sobraria
       uma credencial válida sem consumidor, até expirar.
    """
    from app import config
    from app.main import app

    caminhos = {getattr(r, "path", "") for r in app.routes}
    assert "/api/cert-installer/prepare" in caminhos, (
        "a rota voltou em 23/08 — se sumiu de novo, foi sem querer"
    )
    # O caminho de DOWNLOAD saiu no mesmo dia, algumas horas depois. A ressalva
    # que eu tinha feito — "o .exe é como o agente chega na primeira vez" —
    # estava errada: o agente chega pelo instalador do Hardlyze, distribuído por
    # fora. Sem esse furo, sobra a razão de remover: dois caminhos para emitir
    # token são duas superfícies para a entrega de uma chave privada.
    assert "/api/cert-installer/preparar-download" not in caminhos
    assert "/instalador/baixar/{token}" not in caminhos

    # `/claim` FICA, e não por descuido: nasceu para o .exe avulso, mas é o
    # caminho que o AGENTE usa — ele também chega sem credencial neste portal,
    # tendo só o token. Removê-la quebraria a única instalação que restou.
    assert "/api/cert-installer/claim" in caminhos
    # O portão que impede emitir token sem ter para quem mandar era a ponte
    # com o INVENT; desde 08/10/2026 é a bandeja autorizada da máquina.
    from app.rotas import instalador

    assert hasattr(instalador, "_exigir_maquina_autorizada"), (
        "sumiu o portão que impede emitir token sem ter para quem mandar"
    )


def test_maquina_da_custodia_fica_no_cabecalho() -> None:
    """
    Desde a chave composta, desativar custódia vale para UMA estação. Quem vai
    clicar precisa ver qual ANTES de agir — no rodapé, lia-se depois.
    """
    html = _html("/instalador")
    assert 'id="badgeMaquina"' in html
    assert "Vale só para o servidor indicado" in html


# ──────────────────────────────────────────────────────────────────────────
# 4. Remoção não é tentativa de instalação; incompleto diz o que faltou
#    (07/12/2026). Em produção, 51 das 63 linhas "Sem desfecho" desde setembro
#    eram REMOVIDO: a bandeja tirou da estação um certificado fora da carteira.
#    Apareciam com as três etapas vazias e contavam como tentativa.
# ──────────────────────────────────────────────────────────────────────────

def _removido(n: int, motivo: str, email: str = "regina@x.com") -> dict:
    e = _ev(f"rm{n}", "REMOVIDO", 5 + n, status="OK", detail=motivo, email=email, cert=None)
    e["token_id"] = None
    e["id"] = f"rm-{n}"
    e["fingerprint"] = f"fp{n}"
    return e


def test_remocao_tem_desfecho_proprio(banco: _Fake) -> None:
    banco.linhas.append(_removido(1, "fora da carteira"))
    c = next(c for c in ci.cadeias_de_instalacao() if c["desfecho"] == "removido")
    assert c["parou_em"] is None and c["motivos"] == []
    assert c["aviso"] == "fora da carteira"
    assert c["eventos"][0]["fingerprint"] == "fp1"


def test_remocao_nao_conta_como_tentativa(banco: _Fake) -> None:
    banco.linhas += [_removido(1, "fora da carteira"), _removido(2, "saiu no Acessórias")]
    r = ci.resumo_das_cadeias(ci.cadeias_de_instalacao())
    assert r["total"] == 5 and r["incompletas"] == 1 and r["removidas"] == 2
    assert r["taxa_conclusao"] == 20


def test_incompleto_diz_onde_a_bandeja_parou(banco: _Fake) -> None:
    banco.linhas += [_ev("t-sem-fim", "SOLICITADO", 20), _ev("t-sem-fim", "REDIMIDO", 19)]
    por = {c["token_id"]: c for c in ci.cadeias_de_instalacao()}
    assert "não buscou" in por["t-parada"]["aviso"]
    assert "não confirmou" in por["t-sem-fim"]["aviso"]
    assert por["t-ok"]["aviso"] == ""


def test_remocao_que_falhou_conta_como_falha_e_causa(banco: _Fake) -> None:
    """Revisão de 07/12/2026: a remoção com falha não pode sumir como "Removido"."""
    e = _removido(3, "não foi possível remover")
    e["status"] = "FALHA"
    banco.linhas.append(e)
    banco.linhas.append(_removido(4, "fora da carteira"))
    cad = ci.cadeias_de_instalacao()
    assert [c["desfecho"] for c in cad if c["token_id"] is None] .count("falhou") == 1
    r = ci.resumo_das_cadeias(cad)
    assert r["removidas"] == 1 and r["falhadas"] == 4
    assert "fora da carteira" not in r["causas"]


def test_titulares_so_aceita_colunas_conhecidas() -> None:
    with pytest.raises(ValueError):
        ci.titulares_do_cofre(["x"], coluna="id; drop")
