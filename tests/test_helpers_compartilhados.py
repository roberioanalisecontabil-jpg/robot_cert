"""Helpers compartilhados entre `static/ui-common.js` e os templates.

**Escrito depois de um defeito que 500 testes deixaram passar.**

Em 16/08/2026 três telas — `dashboard.html`, `carteiras.html` e os painéis
novos de `instalador.html` — **usavam `esc()` sem que nada a definisse**. A
função estava duplicada em seis outros templates e não existia em
`ui-common.js`. Toda função de render dessas três telas chamava `esc()` e
estourava `ReferenceError` no navegador: as páginas subiram quebradas em
produção.

A suíte não pegou porque **lê o HTML de origem e nunca executa o JavaScript**.
É a limitação que eu já tinha reconhecido em outro teste ("garante a forma, não
o comportamento") — e ela cobrou.

**O alcance deste arquivo é deliberadamente estreito.** Não é um linter de
JavaScript: identificar toda referência indefinida exigiria um parser de
verdade, e tentar isso com expressão regular gera falso positivo em cada
`"1 certificado(s)"` e `var(--token)` dentro de string. O que ele faz é
verificar os helpers que `ui-common.js` publica — que é exatamente a classe do
defeito: página que chama um helper compartilhado que não está lá.
"""

import re
from pathlib import Path
from typing import Set

import pytest

RAIZ = Path(__file__).resolve().parent.parent
UI_COMMON = RAIZ / "static" / "ui-common.js"
TEMPLATES = RAIZ / "templates"


def _paginas():
    """Templates com script próprio. O partial da sidebar não tem."""
    return [
        f for f in sorted(TEMPLATES.glob("*.html"))
        if f.name != "_sidebar.html" and "<script" in f.read_text(encoding="utf-8")
    ]


def _helpers_publicados() -> Set[str]:
    """Funções de topo de `ui-common.js`, sem as privadas (prefixo `_`)."""
    src = UI_COMMON.read_text(encoding="utf-8")
    return {n for n in re.findall(r"^function\s+(\w+)\s*\(", src, re.M) if not n.startswith("_")}


def _script_da_pagina(f: Path) -> str:
    return "\n".join(
        re.findall(r"<script[^>]*>(.*?)</script>", f.read_text(encoding="utf-8"), re.DOTALL)
    )


# ──────────────────────────────────────────────────────────────────────────
# 1. O defeito exato
# ──────────────────────────────────────────────────────────────────────────

def test_esc_existe_em_ui_common() -> None:
    """
    `esc` escapa dado que vem do CN do certificado — controlado por quem gera o
    `.pfx`. A CSP com nonce bloqueia script inline, mas markup injetado ainda
    desfigura a tela, e depender só da CSP é ter uma camada de defesa.
    """
    assert re.search(r"^function esc\(", UI_COMMON.read_text(encoding="utf-8"), re.M)


def test_nenhum_template_redefine_helper_compartilhado() -> None:
    """
    Redefinir local sombreia o compartilhado e as duas versões divergem em
    silêncio — foi assim que `esc` acabou em seis cópias enquanto três telas
    ficavam sem nenhuma.
    """
    publicados = _helpers_publicados()
    reincidentes = []
    for f in _paginas():
        locais = set(re.findall(r"function\s+(\w+)\s*\(", _script_da_pagina(f)))
        for nome in sorted(locais & publicados):
            reincidentes.append(f"{f.name}:{nome}")
    assert not reincidentes, (
        f"helper compartilhado redefinido localmente: {reincidentes} — "
        "use o de ui-common.js ou renomeie o local"
    )


@pytest.mark.parametrize("pagina", [f.name for f in _paginas()])
def test_helper_usado_esta_disponivel(pagina: str) -> None:
    """
    Todo helper de `ui-common.js` chamado pela página tem de estar lá.

    É o teste que teria pegado o defeito de 16/08: `dashboard.html` chamava
    `esc()` 5 vezes, `carteiras.html` 16 e `instalador.html` 22, e nenhuma das
    três tinha a função ao alcance.
    """
    f = TEMPLATES / pagina
    corpo = _script_da_pagina(f)
    publicados = _helpers_publicados()

    usados = {
        n for n in re.findall(r"(?<![.\w$])([a-zA-Z_$][\w$]*)\s*\(", corpo)
        if n in publicados
    }
    locais = set(re.findall(r"function\s+(\w+)\s*\(", corpo))
    indisponiveis = sorted(usados - publicados - locais)
    assert not indisponiveis, f"{pagina} chama {indisponiveis}, que ninguém define"


def test_ui_common_carrega_antes_do_script_da_pagina() -> None:
    """
    Ordem importa: o script inline roda na hora, e um helper ainda não
    carregado é `ReferenceError` — o mesmo sintoma, por outra causa.
    """
    for f in _paginas():
        html = f.read_text(encoding="utf-8")
        pos_comum = html.find("ui-common.js")
        if pos_comum == -1:
            # Só as páginas públicas (login e privacidade) não usam ui-common.js.
            assert f.name in ("login.html", "privacidade.html"), f"{f.name} não carrega ui-common.js"
            continue

        # O script da página é o primeiro `<script>` SEM `src` — algumas telas
        # carregam o ui-common.js com `nonce` também, e procurar por `<script
        # nonce=` casaria com a própria tag do arquivo externo.
        inline = [
            m.start() for m in re.finditer(r"<script(?![^>]*\ssrc=)[^>]*>", html)
        ]
        if f.name == "perfil.html":
            # Meu perfil (25/11/2026) tem o script em static/perfil.js.
            assert pos_comum < html.index("/static/perfil.js"), "perfil.js antes do ui-common.js"
            continue
        if f.name == "auditoria.html":
            # Auditoria (26/11/2026) tem o script em static/auditoria.js.
            assert pos_comum < html.index("/static/auditoria.js"), "auditoria.js antes do ui-common.js"
            continue
        if f.name == "wiki.html":
            # A wiki é texto renderizado no servidor: não tem script próprio,
            # só o ui-common.js (menu por papel, sair, app autenticador).
            assert not inline, "wiki.html ganhou script próprio; tire esta exceção"
            continue
        assert inline, f"{f.name}: script da página não encontrado"
        assert pos_comum < inline[0], f"{f.name}: ui-common.js depois do script da página"


# ──────────────────────────────────────────────────────────────────────────
# 2. Escape onde o dado é de terceiro
# ──────────────────────────────────────────────────────────────────────────

def test_render_empty_state_escapa_o_que_interpola() -> None:
    """
    Achado M8 da auditoria de 02/08. `showToast` já usava `textContent`;
    `renderEmptyState` montava `innerHTML` com título e descrição crus.
    """
    src = UI_COMMON.read_text(encoding="utf-8")
    bloco = src[src.index("function renderEmptyState") :]
    bloco = bloco[: bloco.index("\n}")]
    for campo in ("title", "description", "actionText"):
        assert f"esc({campo})" in bloco, f"{campo} entra no innerHTML sem escape"


# ──────────────────────────────────────────────────────────────────────────
# 3. Tokens CSS: usar um que não existe falha em silêncio
# ──────────────────────────────────────────────────────────────────────────

def test_templates_so_usam_tokens_que_existem() -> None:
    """
    `var(--x)` sem fallback, com `--x` inexistente, faz o navegador **descartar
    a declaração inteira** — a cor simplesmente não é aplicada, sem erro. Com
    fallback é pior ainda: aplica o fallback e parece funcionar.

    Dois casos reais em 16/08:

    - `.role-gestor` usava `var(--expiring-bg, var(--ok-bg))`. O token nunca
      existiu (o certo é `--warning-bg`), então o badge GESTOR ficava
      **idêntico ao de usuário comum**.
    - `usuarios.html` pintava mensagens de erro com `var(--danger)`, sem
      fallback. O token é `--danger-text`; a declaração era descartada e o erro
      saía na cor normal do texto.
    """
    css = (RAIZ / "static" / "style.css").read_text(encoding="utf-8")
    definidos = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
    assert definidos, "nenhum token encontrado no style.css"

    # Página que carrega o Águia DS (login desde 05/11/2026) também conta os
    # tokens dele e os que ela mesma define.
    aguia = set(re.findall(r"(--[a-z0-9-]+)\s*:", (RAIZ / "static" / "aguia-tokens.css").read_text(encoding="utf-8")))

    faltando = {}
    for f in sorted(TEMPLATES.glob("*.html")):
        texto = f.read_text(encoding="utf-8")
        usados = set(re.findall(r"var\((--[a-z0-9-]+)", texto))
        validos = definidos
        if "aguia-tokens.css" in texto:
            validos = definidos | aguia | set(re.findall(r"(--[a-z0-9-]+)\s*:", texto))
        fora = sorted(usados - validos)
        if fora:
            faltando[f.name] = fora
    assert not faltando, f"tokens usados e nunca definidos: {faltando}"


# Termos de pt-PT que apareciam nos textos de UI até 17/08/2026 (B8 da
# auditoria de 02/08). Radical, e não a palavra inteira, para pegar plural e a
# forma "registo(s)" que a paginação usava.
TERMOS_PT_PT = {
    "registo": "registro",
    "ficheiro": "arquivo",
    "detetad": "detectad",
    "utilizador": "usuário",
    "ecrã": "tela",
    "; a usar": "; usando o",
}


def test_ui_nao_mistura_pt_br_com_pt_pt() -> None:
    """
    Os textos de UI misturavam as duas normas: "registos", "ficheiro" e
    "detetada" convivendo com "registros", "arquivo" e "detectada", em 19
    pontos de 8 arquivos.

    Não é preciosismo de idioma. O usuário final lê "Registos por página" numa
    tela e "registros" na seguinte, e a inconsistência é o tipo de coisa que
    faz o produto parecer montado por pessoas que não se falam.

    Existe como teste, e não como correção pontual, porque a mistura não chegou
    de uma vez: entrou aos poucos, uma tela por vez, sem nada acusando. Sem uma
    trava, volta pelo mesmo caminho.

    Alcance: templates, CSS e JS — o que o usuário lê. Comentários e docstrings
    do Python foram normalizados junto, mas não são vigiados aqui: travá-los
    daria falso positivo em cada citação de nome de arquivo.
    """
    achados = {}
    alvos = sorted(TEMPLATES.glob("*.html")) + sorted((RAIZ / "static").glob("*.js")) \
        + sorted((RAIZ / "static").glob("*.css"))
    for f in alvos:
        texto = f.read_text(encoding="utf-8")
        baixo = texto.lower()
        encontrados = sorted(
            f"{termo} → {troca}" for termo, troca in TERMOS_PT_PT.items()
            if termo.lower() in baixo
        )
        if encontrados:
            achados[f.name] = encontrados
    assert not achados, f"texto de UI em pt-PT: {achados}"


def test_js_nao_atribui_cor_literal_a_style() -> None:
    """
    Cor literal atribuída por JavaScript (`el.style.color = '#b45309'`) escapa
    de toda revisão de tema: não está no CSS, não está num `style="..."` do
    HTML, e o tema escuro não a alcança.

    Foi assim que a última cor escrita à mão sobreviveu ao M2 da auditoria —
    dentro de um ternário, com um ramo tokenizado e o outro não, na mesma
    linha: `nErros ? '#b45309' : 'var(--ok)'`. Em tema escuro ela ficava com
    contraste baixo, justamente na mensagem que diz quantas linhas do CSV
    falharam.

    **Alcance estreito de propósito.** Não proíbe cor literal em qualquer
    lugar: os documentos de exportação montados com `window.open()` +
    `document.write()` usam cinzas fixos e estão certos — vão para papel ou
    PDF, sem acesso a `style.css` nem aos tokens. Tintas com alfa
    (`rgba(255, 59, 48, 0.25)`) no CSS das telas também ficam de fora, porque
    trocá-las mudaria a aparência. O que este teste cobre é o caso em que a
    cor é claramente indevida e não há motivo legítimo para escrevê-la.
    """
    padrao = re.compile(
        r"\.style\.[A-Za-z]+\s*=\s*[^;\n]*?"
        r"(#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d)"
    )
    achados = {}
    for f in sorted(TEMPLATES.glob("*.html")) + sorted((RAIZ / "static").glob("*.js")):
        linhas = [
            f"{n}: {linha.strip()[:90]}"
            for n, linha in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
            if padrao.search(linha)
        ]
        if linhas:
            achados[f.name] = linhas
    assert not achados, (
        "cor literal atribuída por JavaScript — use um token var(--...): "
        f"{achados}"
    )


def test_os_dois_blocos_de_tema_escuro_definem_os_mesmos_tokens() -> None:
    """
    O tema escuro é declarado DUAS vezes: em `:root[data-theme="dark"]`, para a
    escolha manual, e dentro de `@media (prefers-color-scheme: dark)`, para
    quem segue o sistema. O `style.css` já traz um comentário pedindo "MANTER
    SINCRONIZADO" — e comentário pedindo disciplina é uma tarefa que ninguém
    executa quando está com pressa.

    O sintoma de dessincronizar é sutil e enganoso: quem escolhe "escuro" no
    seletor vê uma cor, quem deixa no automático vê outra, e ambos os caminhos
    "funcionam". Não há erro, e quem reportar vai descrever uma tela que a
    outra pessoa não consegue reproduzir.

    Este teste é a resposta ao M1 da auditoria ("tokens de cor duplicados em
    dois blocos"). Não desduplica — desduplicar exigiria mexer na cascata dos
    dois seletores, com risco visual que a suíte não consegue ver, porque ela
    lê o CSS e nunca renderiza nada. Trava a divergência, que é o que de fato
    machuca.
    """
    bruto = (RAIZ / "static" / "style.css").read_text(encoding="utf-8")

    # Os comentários saem ANTES de procurar os marcadores. Sem isto, o `index`
    # abaixo casa com a primeira ocorrência do literal no arquivo — e este
    # projeto comenta o porquê de cada decisão, então uma frase explicando
    # `@media (prefers-color-scheme: dark)` dentro do `:root` claro fazia
    # `ini_auto` cair ANTES de `ini_manual`. O recorte manual virava string
    # vazia e o teste acusava divergência total onde não havia nenhuma.
    # Falha-aberta ao contrário: barulhenta, mas apontando para o lugar errado.
    css = re.sub(r"/\*.*?\*/", "", bruto, flags=re.S)

    ini_manual = css.index(':root[data-theme="dark"]')
    ini_auto = css.index("@media (prefers-color-scheme: dark)")
    manual = css[ini_manual:ini_auto]
    # O bloco do @media termina no fecho do seletor interno; pegar até o
    # próximo seletor de nível superior basta e evita depender de contagem de
    # chaves.
    auto = css[ini_auto:css.index("\n* {", ini_auto)]

    def tokens(trecho: str) -> set:
        return set(re.findall(r"(--[a-z0-9-]+)\s*:", trecho))

    so_manual = sorted(tokens(manual) - tokens(auto))
    so_auto = sorted(tokens(auto) - tokens(manual))

    assert not so_manual and not so_auto, (
        "os dois blocos de tema escuro divergiram — quem escolhe 'escuro' no "
        "seletor veria cores diferentes de quem segue o sistema.\n"
        f"  só em :root[data-theme=dark]: {so_manual}\n"
        f"  só em @media prefers-color-scheme: {so_auto}"
    )


def test_arquivos_duplicados_sao_alcancaveis_por_teclado() -> None:
    """
    As linhas de duplicidade mostram os caminhos dos arquivos — a informação
    que responde "quais arquivos são esses". Até 17/08/2026 isso vivia num
    balão só de `mouseover`, e quem navega por teclado nunca chegava lá.

    Em 24/09/2026 o balão saiu: a linha virou um `<details class="ag-accordion">`
    (seção 39 do Águia DS), que abre por Enter/Espaço no `<summary>` sem
    JavaScript nenhum — a acessibilidade vem do elemento nativo, não de
    ouvintes de foco. Este teste confere a FORMA: que o acordeão continua sendo
    o que carrega a lista de arquivos e que ele usa o `<summary>` (é o summary
    que entra na ordem de Tab). A suíte não executa JavaScript nem renderiza.

    Vale porque a regressão provável é de forma: alguém reescreve a linha com
    um `<div>` clicável e a lista some do teclado em silêncio.
    """
    fonte = (TEMPLATES / "duplicidades.html").read_text(encoding="utf-8")

    assert 'det.className = "ag-accordion cg-dup"' in fonte, (
        "a linha de duplicidade deixou de ser um <details class=\"ag-accordion\">; "
        "a lista de arquivos volta a depender de mouse"
    )
    assert 'document.createElement("summary")' in fonte and 'sum.className = "ag-accordion__topo"' in fonte, (
        "o acordeão precisa de <summary class=\"ag-accordion__topo\">: é ele que "
        "entra na ordem de Tab e abre por Enter/Espaço"
    )
    assert "det.appendChild(elArquivos(" in fonte, (
        "a lista de arquivos (elArquivos) tem de ficar DENTRO do <details>, "
        "senão o acordeão abre nada"
    )
    # Caminho completo sempre acessível: no title do <code> e no botão de copiar.
    assert "code.title = completo" in fonte
    assert 'b.setAttribute("data-copiar", completo)' in fonte

def test_status_de_certificado_nao_e_montado_a_mao_no_template() -> None:
    """
    O mapeamento estado→badge estava escrito duas vezes, em `index.html` e
    `colaborador_certificados.html`. Duas cópias da mesma regra divergem — foi
    assim que os textos de UI acabaram misturando pt-BR e pt-PT, uma tela por
    vez, sem nada acusando.

    Desde 17/08 a aparência mora em `badgeStatus` (ui-common.js), e os
    templates só resolvem QUAL é o estado. Este teste impede a terceira cópia.

    **Não proíbe `badge-ok`/`badge-bad` em geral.** `instalador.html` os usa
    para custódia ativa/desativada, que não é estado de certificado e monta o
    elemento com `createElement` + `textContent`. O que se proíbe é montar a
    STRING HTML do badge no template, que é a forma que as duas cópias tinham.
    """
    ofensores = {}
    for f in _paginas():
        achados = re.findall(
            r"""class=["']badge\s+badge-[a-z]+["']""", f.read_text(encoding="utf-8")
        )
        if achados:
            ofensores[f.name] = sorted(set(achados))
    assert not ofensores, (
        "badge de status montado à mão no template — use `badgeStatus()` de "
        f"ui-common.js: {ofensores}"
    )


def test_badge_de_status_tem_glifo_de_forma() -> None:
    """
    A2 da auditoria. O texto do badge ("Ativo"/"Vencido") já cumpre o WCAG
    1.4.1 — cor não é o único meio —, então o glifo **não é conformidade**: é
    leitura à distância. Numa tabela de centenas de linhas a forma se reconhece
    antes da palavra, e com deuteranopia (~8% dos homens) o verde e o laranja
    convergem, deixando só a leitura como saída.

    Ele também desfaz uma ambiguidade real: `erro` e `fora_do_padrao` dividem a
    classe `badge-bad` e eram visualmente idênticos.

    O `aria-hidden` é a outra metade: sem ele o leitor de tela anunciaria
    "marca de seleção Ativo", lendo duas vezes a mesma informação.
    """
    src = UI_COMMON.read_text(encoding="utf-8")

    bloco = src[src.index("const BADGE_STATUS"):src.index("function badgeStatus")]
    sem_glifo = [
        chave for chave in re.findall(r"^\s*(\w+):\s*\{", bloco, re.M)
        if "glifo" not in bloco.split(chave + ":")[1].split("},")[0]
    ]
    assert not sem_glifo, f"estado sem glifo de forma: {sem_glifo}"

    corpo = src[src.index("function badgeStatus"):]
    assert 'aria-hidden="true"' in corpo.split("\n}")[0], (
        "o glifo perdeu aria-hidden; o leitor de tela passa a anunciá-lo junto "
        "do texto, repetindo a informação"
    )


# Telas que ainda usam `confirm()` nativo. A lista ENCOLHE: ao converter uma,
# remova-a daqui. Deixá-la crescer é o sinal de que a conversão parou.
DIALOGOS_NATIVOS_PENDENTES = {"carteiras.html"}


def _sem_comentarios(texto: str) -> str:
    """Remove comentário HTML, de bloco e de linha — senão o próprio texto que
    explica por que `confirm()` saiu faria o teste acusar."""
    texto = re.sub(r"<!--.*?-->", "", texto, flags=re.S)
    texto = re.sub(r"/\*.*?\*/", "", texto, flags=re.S)
    return re.sub(r"//[^\n]*", "", texto)


def test_nenhuma_tela_nova_usa_alert_confirm_ou_prompt() -> None:
    """
    `alert()`, `confirm()` e `prompt()` travam a aba inteira, não aceitam
    estilo, e o `prompt()` ainda mostra o que se digita — inclusive senha — em
    texto claro.

    Existe como teste porque a auditoria de 02/08 registrou "os 17 `alert()`
    eliminados" e ninguém notou que `prompt()` e `confirm()` continuaram sendo
    o **fluxo principal** de `/usuarios`: editar um usuário eram três `prompt()`
    encadeados, com o nível digitado como texto livre, e redefinir senha era um
    `prompt()` mostrando a senha na tela. Contar uma família e esquecer as
    outras duas é o tipo de coisa que só um teste percebe.

    Substitutos em `ui-common.js`: `showToast` para avisar, `confirmarAcao`
    para perguntar, e `<dialog class="modal">` para formulário.
    """
    ofensores = {}
    for f in _paginas() + [UI_COMMON]:
        if f.name in DIALOGOS_NATIVOS_PENDENTES:
            continue
        achados = re.findall(
            r"(?<![\w.])(alert|confirm|prompt)\s*\(", _sem_comentarios(f.read_text(encoding="utf-8"))
        )
        # `confirmarAcao` contém "confirmar", não "confirm(" — o lookbehind já
        # separa, mas a asserção lista o que achou para o erro ser acionável.
        if achados:
            ofensores[f.name] = sorted(set(achados))
    assert not ofensores, (
        "diálogo nativo do navegador em tela já convertida — use showToast, "
        f"confirmarAcao ou <dialog class=\"modal\">: {ofensores}"
    )


def test_a_lista_de_pendentes_nao_mente() -> None:
    """
    Trava do teste acima: se alguém converter `carteiras.html` e esquecer de
    tirá-la da lista, a exceção some sem ninguém saber — e a próxima tela a
    usar `confirm()` passaria batida por herdar a isenção.
    """
    ainda_usam = {
        f.name for f in _paginas()
        if re.search(r"(?<![\w.])(alert|confirm|prompt)\s*\(",
                     _sem_comentarios(f.read_text(encoding="utf-8")))
    }
    sobrando = sorted(DIALOGOS_NATIVOS_PENDENTES - ainda_usam)
    assert not sobrando, (
        f"{sobrando} não usa mais diálogo nativo — remova de "
        "DIALOGOS_NATIVOS_PENDENTES para a tela passar a ser vigiada"
    )


def test_nenhum_getelementbyid_aponta_para_id_inexistente() -> None:
    """
    `getElementById` de um id que não existe devolve `null`, e o erro só
    aparece na linha seguinte, como "cannot read property of null" — longe da
    causa, e só quando aquele caminho do código roda.

    Escrito depois da reforma de `/usuarios` em 18/08, que removeu o formulário
    de cadastro da página inteiro. Sobraram seis referências a `new-name`,
    `new-email`, `msg-create` e afins; conferi à mão e não sobrou nenhuma, mas
    "conferi à mão" é exatamente o que falha na próxima reforma.

    Segue o `{% include %}` da sidebar, senão os `nav-*` do partial apareceriam
    como órfãos em todas as telas.
    """
    partial = (TEMPLATES / "_sidebar.html").read_text(encoding="utf-8")
    ids_do_partial = set(re.findall(r"""\bid=["']([A-Za-z0-9_-]+)["']""", partial))

    orfaos = {}
    for f in _paginas():
        txt = f.read_text(encoding="utf-8")
        existentes = set(re.findall(r"""\bid=["']([A-Za-z0-9_-]+)["']""", txt))
        if "_sidebar.html" in txt:
            existentes |= ids_do_partial
        usados = set(
            re.findall(r"""getElementById\(\s*["']([A-Za-z0-9_-]+)["']\s*\)""", txt)
        )
        fora = sorted(usados - existentes)
        if fora:
            orfaos[f.name] = fora

    assert not orfaos, (
        "getElementById aponta para id que não existe no template: "
        f"{orfaos}"
    )
