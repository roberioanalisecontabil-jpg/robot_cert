"""
Módulo Instalador de Certificados Digitais.

Lógica de negócio para:
- Cifrar/decifrar PFX em repouso (AES-256-GCM com chave do servidor)
- Armazenar PFX cifrado no banco (cert_pfx_store)
- Gerar tokens de instalação de uso único com TTL
- Montar bundle criptografado ponta a ponta (ECDH + AES-256-GCM)
- Trilha de auditoria (install_log)
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Union

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric.ec import (
    ECDH,
    EllipticCurvePublicKey,
)
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes, serialization

from app import config

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────
# Helpers de criptografia
# ──────────────────────────────────────────────────────────────────────────

# Versão da chave de cifragem em repouso — vem do AMBIENTE desde o lote 8 da
# auditoria (`config.CERT_ENCRYPTION_KEY_VERSION`). Até então era a constante
# 1 aqui, e por isso a rotação documentada nunca funcionou (achado #42): a
# chave "anterior" só é consultada para linhas de versão diferente da em
# vigor, e a em vigor nunca deixava de ser 1. Cada linha de cert_pfx_store
# grava a versão sob a qual foi cifrada; ao rotacionar, os registros antigos
# continuam decifráveis pela chave da versão deles até `recifrar_cofre`
# reprocessá-los.


def versao_corrente() -> int:
    """Versão sob a qual CERT_ENCRYPTION_KEY está em vigor."""
    return int(getattr(config, "CERT_ENCRYPTION_KEY_VERSION", 1) or 1)


def versao_corrente_senha() -> int:
    """Versão sob a qual CERT_PASSWORD_ENCRYPTION_KEY está em vigor (#19)."""
    return int(getattr(config, "CERT_PASSWORD_ENCRYPTION_KEY_VERSION", 1) or 1)


# Versão do ENVELOPE: 0 = AES-GCM sem dados associados (tudo o que foi gravado
# antes do lote 8); 1 = com AAD "machine_id|fingerprint|key_version" (#55).
# Guardada por linha em `aad_version` para a decifra saber o que esperar sem
# adivinhar — tentar "com e sem" aceitaria o envelope antigo para sempre.
AAD_VERSAO_ATUAL = 1


class EnvelopeLegado(RuntimeError):
    """Linha no envelope antigo (sem AAD) com `COFRE_EXIGE_AAD` ligada."""


def _chave_hex(raw: str, nome: str) -> bytes:
    if not raw or len(raw) != 64:
        raise RuntimeError(
            f"{nome} não configurada ou inválida. "
            "Gere com: python -c \"import secrets; print(secrets.token_hex(32))\""
        )
    return bytes.fromhex(raw)


def _get_server_key(version: Optional[int] = None) -> bytes:
    """
    Chave AES-256 do servidor (32 bytes) a partir do hex no .env.

    `version` sustenta a rotação: a chave em vigor vem de CERT_ENCRYPTION_KEY e
    as anteriores de CERT_ENCRYPTION_KEY_V<n>, que o config carrega do ambiente.
    Até 15/08 esse segundo caminho não funcionava — o config não expunha as
    variáveis, e qualquer versão anterior estourava como "chave não configurada".
    """
    if version is None or version == versao_corrente():
        return _chave_hex(config.CERT_ENCRYPTION_KEY, f"CERT_ENCRYPTION_KEY (versão {versao_corrente()})")
    raw = getattr(config, f"CERT_ENCRYPTION_KEY_V{version}", "") or ""
    return _chave_hex(raw, f"CERT_ENCRYPTION_KEY_V{version} (versão {version})")


def _get_password_key(version: Optional[int] = None) -> bytes:
    """
    Chave AES-256 dedicada à senha do PFX, pela versão (#19).

    Separada de propósito de `_get_server_key`: guardar senha e certificado sob
    a mesma chave foi o defeito que tirou a senha do banco em 03/08. Recusa-se a
    operar se as duas em vigor forem iguais — seria o mesmo defeito com outro nome.
    """
    if version is None or version == versao_corrente_senha():
        raw = config.CERT_PASSWORD_ENCRYPTION_KEY
        chave = _chave_hex(raw, "CERT_PASSWORD_ENCRYPTION_KEY")
        if raw == config.CERT_ENCRYPTION_KEY:
            raise RuntimeError(
                "CERT_PASSWORD_ENCRYPTION_KEY não pode ser igual a CERT_ENCRYPTION_KEY: "
                "senha e PFX sob a mesma chave anulam a separação que justifica guardar a senha."
            )
        return chave
    raw = getattr(config, f"CERT_PASSWORD_ENCRYPTION_KEY_V{version}", "") or ""
    return _chave_hex(raw, f"CERT_PASSWORD_ENCRYPTION_KEY_V{version} (versão {version})")


def aad_do_pfx(machine_id: str, fingerprint: str, key_version: int) -> bytes:
    """Dados associados do PFX (#55): amarram o ciphertext à linha. Trocar o
    ciphertext de máquina ou de fingerprint — ou rebaixar a versão — faz a
    tag do GCM falhar em vez de entregar o PFX de outro certificado."""
    return f"{machine_id}|{fingerprint}|{int(key_version)}".encode("utf-8")


def aad_da_senha(machine_id: str, fingerprint: str, password_key_version: int) -> bytes:
    """Mesma ideia para a senha; o marcador "senha" impede usar o AAD do PFX
    para a senha e vice-versa."""
    return f"{machine_id}|{fingerprint}|senha|{int(password_key_version)}".encode("utf-8")


def _cifrar(key: bytes, dados: bytes, aad: Optional[bytes]) -> Tuple[str, str, str]:
    aesgcm = AESGCM(key)
    nonce = os.urandom(12)  # 96 bits para AES-GCM
    # AESGCM.encrypt appends the 16-byte tag to the ciphertext
    ct_with_tag = aesgcm.encrypt(nonce, dados, aad)
    return (
        base64.b64encode(ct_with_tag[:-16]).decode(),
        base64.b64encode(nonce).decode(),
        base64.b64encode(ct_with_tag[-16:]).decode(),
    )


def _decifrar(key: bytes, ct_b64: str, iv_b64: str, tag_b64: str, aad: Optional[bytes]) -> bytes:
    aesgcm = AESGCM(key)
    nonce = base64.b64decode(iv_b64)
    ct = base64.b64decode(ct_b64)
    tag = base64.b64decode(tag_b64)
    # AESGCM.decrypt expects ciphertext || tag
    return aesgcm.decrypt(nonce, ct + tag, aad)


def encrypt_password_at_rest(password: str, aad: Optional[bytes] = None) -> Tuple[str, str, str]:
    """Cifra a senha do PFX com a chave dedicada EM VIGOR. Retorna (ct_b64, iv_b64, tag_b64)."""
    return _cifrar(_get_password_key(), password.encode("utf-8"), aad)


def decrypt_password_at_rest(
    ct_b64: str, iv_b64: str, tag_b64: str, key_version: Optional[int] = None, aad: Optional[bytes] = None
) -> str:
    """Inverso de `encrypt_password_at_rest`, com a chave da versão gravada na linha."""
    return _decifrar(_get_password_key(key_version), ct_b64, iv_b64, tag_b64, aad).decode("utf-8")


def encrypt_pfx_at_rest(pfx_bytes: bytes, aad: Optional[bytes] = None) -> Tuple[str, str, str]:
    """
    Cifra um PFX com AES-256-GCM usando a chave do servidor em vigor.
    Retorna (ciphertext_b64, iv_b64, auth_tag_b64).
    """
    return _cifrar(_get_server_key(), pfx_bytes, aad)


def decrypt_pfx_at_rest(
    ciphertext_b64: str,
    iv_b64: str,
    auth_tag_b64: str,
    key_version: Optional[int] = None,
    aad: Optional[bytes] = None,
) -> bytes:
    """Decifra um PFX armazenado no banco, com a chave da versão em que foi gravado."""
    return _decifrar(_get_server_key(key_version), ciphertext_b64, iv_b64, auth_tag_b64, aad)


# Uma vez por processo: com centenas de linhas no envelope antigo, avisar a
# cada decifra afogaria o log — e o número certo está no diagnóstico.
_avisou_envelope_legado = False


def _aad_da_linha(row: Dict[str, Any], senha: bool) -> Optional[bytes]:
    """O AAD que a linha exige, pelo `aad_version` gravado; None no envelope antigo.

    Envelope antigo com `COFRE_EXIGE_AAD` ligada é recusado: depois de
    `recifrar_cofre` zerar as linhas sem AAD, aceitar o envelope antigo só
    serviria a quem rebaixasse uma linha para trocar o ciphertext (#55).
    """
    global _avisou_envelope_legado
    aad_version = int(row.get("aad_version") or 0)
    if aad_version >= 1:
        if senha:
            return aad_da_senha(str(row.get("machine_id") or ""), str(row.get("fingerprint") or ""),
                                int(row.get("password_key_version") or 1))
        return aad_do_pfx(str(row.get("machine_id") or ""), str(row.get("fingerprint") or ""),
                          int(row.get("key_version") or 1))
    if getattr(config, "COFRE_EXIGE_AAD", False):
        raise EnvelopeLegado(
            "registro no envelope antigo (sem dados associados) com COFRE_EXIGE_AAD ligada; "
            "rode 'Recifrar cofre' ou desligue a variável."
        )
    if not _avisou_envelope_legado:
        _avisou_envelope_legado = True
        logger.warning(
            "Cofre com registros no envelope antigo (sem AAD). Rode 'Recifrar cofre' no "
            "Instalador até zerar as linhas sem AAD e ligue COFRE_EXIGE_AAD=1."
        )
    return None


def decifrar_pfx_da_linha(row: Dict[str, Any]) -> bytes:
    """O PFX em claro de uma linha de cert_pfx_store, seja qual for a versão da
    chave e do envelope em que foi gravada. É o ÚNICO caminho de leitura."""
    return decrypt_pfx_at_rest(
        row["encrypted_pfx"], row["pfx_iv"], row["pfx_auth_tag"],
        key_version=int(row.get("key_version") or 1),
        aad=_aad_da_linha(row, senha=False),
    )


def decifrar_senha_da_linha(row: Dict[str, Any]) -> Optional[str]:
    """A senha em claro, ou None quando a linha não a tem. Linha anterior à
    migração do lote 8 não tem `password_key_version`: vale 1, a única
    versão que existia."""
    if not row.get("pfx_password_enc"):
        return None
    return decrypt_password_at_rest(
        row["pfx_password_enc"], row["pfx_password_iv"], row["pfx_password_tag"],
        key_version=int(row.get("password_key_version") or 1),
        aad=_aad_da_linha(row, senha=True),
    )


def precisa_recifrar(row: Dict[str, Any]) -> bool:
    """A linha está fora do estado em vigor (versão do PFX, da senha ou envelope)?"""
    if int(row.get("key_version") or 1) != versao_corrente():
        return True
    if row.get("pfx_password_enc") and int(row.get("password_key_version") or 1) != versao_corrente_senha():
        return True
    return int(row.get("aad_version") or 0) < AAD_VERSAO_ATUAL


def encrypt_bundle_for_client(
    pfx_bytes: bytes,
    client_public_key_spki_b64: str,
) -> Dict[str, str]:
    """
    Cifra um PFX para um cliente usando ECDH efêmero + AES-256-GCM.
    
    O cliente enviou sua chave pública ECDH (SPKI, base64).
    O servidor:
    1. Gera par ECDH efêmero
    2. Deriva chave compartilhada via ECDH + HKDF
    3. Cifra o PFX com AES-256-GCM usando a chave derivada
    4. Retorna: server_public_key + iv + auth_tag + ciphertext
    """
    from cryptography.hazmat.primitives.asymmetric.ec import (
        generate_private_key,
        SECP256R1,
    )

    # Decodificar chave pública do cliente
    client_pub_bytes = base64.b64decode(client_public_key_spki_b64)
    client_pub_key = serialization.load_der_public_key(client_pub_bytes)
    if not isinstance(client_pub_key, EllipticCurvePublicKey):
        raise ValueError("Chave pública do cliente não é ECDH/EC válida")

    # Gerar par efêmero do servidor
    server_private = generate_private_key(SECP256R1())
    server_public = server_private.public_key()

    # Derivar chave compartilhada
    shared_key = server_private.exchange(ECDH(), client_pub_key)
    derived_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"cert-installer-v1",
    ).derive(shared_key)

    # Cifrar PFX
    aesgcm = AESGCM(derived_key)
    nonce = os.urandom(12)
    ct_with_tag = aesgcm.encrypt(nonce, pfx_bytes, None)
    ciphertext = ct_with_tag[:-16]
    auth_tag = ct_with_tag[-16:]

    # Exportar chave pública do servidor para o cliente derivar a mesma chave
    server_pub_bytes = server_public.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    return {
        "serverPublicKey": base64.b64encode(server_pub_bytes).decode(),
        "iv": base64.b64encode(nonce).decode(),
        "authTag": base64.b64encode(auth_tag).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
    }


# ──────────────────────────────────────────────────────────────────────────
# Helpers do banco (reutiliza singleton de settings_state)
# ──────────────────────────────────────────────────────────────────────────

def _banco():
    from app.settings_state import _banco as _sb
    return _sb()


# ──────────────────────────────────────────────────────────────────────────
# CRUD — cert_pfx_store
# ──────────────────────────────────────────────────────────────────────────

@dataclass
class StoredPfx:
    id: str
    fingerprint: str
    machine_id: str
    nome_titular: Optional[str]
    documento: Optional[str]
    documento_tipo: Optional[str]
    subject: Optional[str]
    not_before: Optional[str]
    not_after: Optional[str]
    friendly_name: Optional[str]
    uploaded_at: str


def upsert_pfx(
    fingerprint: str,
    pfx_bytes: bytes,
    machine_id: str,
    password: Optional[str] = None,
    nome_titular: Optional[str] = None,
    documento: Optional[str] = None,
    documento_tipo: Optional[str] = None,
    subject: Optional[str] = None,
    not_before: Optional[str] = None,
    not_after: Optional[str] = None,
    friendly_name: Optional[str] = None,
) -> str:
    """
    Cifra e armazena (ou atualiza) um PFX no banco.
    Retorna o ID do registro.
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")

    versao_pfx = versao_corrente()
    versao_senha = versao_corrente_senha()
    encrypted_pfx, pfx_iv, pfx_auth_tag = encrypt_pfx_at_rest(
        pfx_bytes, aad=aad_do_pfx(machine_id, fingerprint, versao_pfx)
    )

    # A senha volta ao banco — sob chave PRÓPRIA (ver `_get_password_key`).
    #
    # Ela saiu em 03/08 porque estava cifrada com a mesma chave do PFX (um
    # vazamento entregava os dois) e porque o agente podia lê-la do nome do
    # arquivo na pasta de origem. Esse segundo argumento vale para o agente, não
    # para o instalador avulso: a máquina do usuário final não tem a pasta, logo
    # não tem de onde tirar a senha. Sem isto, a importação recusa todo PFX.
    pwd_ct = pwd_iv = pwd_tag = None
    if password:
        pwd_ct, pwd_iv, pwd_tag = encrypt_password_at_rest(
            password, aad=aad_da_senha(machine_id, fingerprint, versao_senha)
        )

    now = datetime.now(timezone.utc).isoformat()
    row = {
        "fingerprint": fingerprint,
        "machine_id": machine_id,
        "nome_titular": nome_titular,
        "documento": documento,
        "documento_tipo": documento_tipo,
        "subject": subject,
        "not_before": not_before,
        "not_after": not_after,
        "friendly_name": friendly_name,
        "encrypted_pfx": encrypted_pfx,
        "pfx_iv": pfx_iv,
        "pfx_auth_tag": pfx_auth_tag,
        # A coluna antiga continua sem uso: guardava a senha sob a chave do PFX.
        "pfx_password": None,
        "pfx_password_enc": pwd_ct,
        "pfx_password_iv": pwd_iv,
        "pfx_password_tag": pwd_tag,
        "key_version": versao_pfx,
        # Lote 8: versão da chave da senha (#19) e do envelope (#55). O banco
        # precisa da migration 20260926100000 para ter as colunas.
        "password_key_version": versao_senha,
        "aad_version": AAD_VERSAO_ATUAL,
        "updated_at": now,
    }

    try:
        r = (
            client.table("cert_pfx_store")
            .upsert(row, on_conflict="machine_id,fingerprint")
            .execute()
        )
        data = r.data
        if data and len(data) > 0:
            return str(data[0].get("id", ""))
        return ""
    except Exception:
        logger.exception("Falha ao gravar PFX no cert_pfx_store")
        raise


def list_available_pfx(machine_id: Optional[str] = None) -> List[StoredPfx]:
    """Lista certificados disponíveis para instalação (sem dados cifrados)."""
    client = _banco()
    if not client:
        return []

    fields = (
        "id, fingerprint, machine_id, nome_titular, documento, documento_tipo, "
        "subject, not_before, not_after, friendly_name, uploaded_at"
    )
    try:
        q = client.table("cert_pfx_store").select(fields)
        if machine_id:
            q = q.eq("machine_id", machine_id)
        q = q.order("uploaded_at", desc=True)
        r = q.execute()
        return [
            StoredPfx(
                id=str(row["id"]),
                fingerprint=str(row.get("fingerprint", "")),
                machine_id=str(row.get("machine_id", "")),
                nome_titular=row.get("nome_titular"),
                documento=row.get("documento"),
                documento_tipo=row.get("documento_tipo"),
                subject=row.get("subject"),
                not_before=row.get("not_before"),
                not_after=row.get("not_after"),
                friendly_name=row.get("friendly_name"),
                uploaded_at=str(row.get("uploaded_at", "")),
            )
            for row in (r.data or [])
        ]
    except Exception:
        logger.exception("Falha ao listar cert_pfx_store")
        return []


def titulares_do_cofre(cert_ids: List[str], coluna: str = "id") -> Dict[str, Dict[str, str]]:
    """id do cofre (ou `fingerprint`) → {nome, documento} (Trilha do Instalador). Só metadados."""
    if coluna not in ("id", "fingerprint"):
        raise ValueError(coluna)
    client = _banco()
    if not client or not cert_ids:
        return {}
    try:
        r = client.table("cert_pfx_store").select(f"{coluna}, nome_titular, documento").in_(coluna, list(cert_ids)).execute()
    except Exception:  # noqa: BLE001 — sem nomes a trilha continua servindo
        logger.exception("Falha ao ler titulares do cofre para a trilha")
        return {}
    from app.cert_scanner import formatar_cnpj_cpf

    out: Dict[str, Dict[str, str]] = {}
    for row in r.data or []:
        doc = so_digitos(row.get("documento"))
        tipo = "cnpj" if len(doc) == 14 else "cpf" if len(doc) == 11 else None
        out[str(row[coluna])] = {
            "nome": str(row.get("nome_titular") or ""),
            "documento": formatar_cnpj_cpf(doc, tipo) or doc,
        }
    return out


def get_pfx_by_ids(cert_ids: List[str]) -> List[Dict[str, Any]]:
    """Busca PFX cifrados por lista de IDs (para montagem do bundle)."""
    client = _banco()
    if not client:
        return []
    try:
        r = (
            client.table("cert_pfx_store")
            .select("*")
            .in_("id", cert_ids)
            .execute()
        )
        return list(r.data or [])
    except Exception:
        logger.exception("Falha ao buscar PFX por IDs")
        return []


# ──────────────────────────────────────────────────────────────────────────
# Custódia do cofre — quais certificados podem ter o PFX armazenado
#
# Desde 15/08/2026 o modelo é OPT-OUT: todo certificado válido do inventário
# entra, menos os que o admin bloqueou. Antes era opt-in, e o resultado eram
# 33 de 560 guardados.
#
# A inversão traz um perigo que não existia. No opt-in, "não consegui ler a
# lista" e "a lista está vazia" levavam ao MESMO resultado seguro: não enviar
# nada. No opt-out são opostos — lista de bloqueios vazia significa "mande
# tudo". Traduzir o código antigo literalmente transformaria falha fechada em
# falha aberta, numa mudança de três linhas e sem sintoma nenhum: tudo
# continuaria funcionando, e chaves privadas demais subiriam.
#
# Por isso as funções abaixo **levantam** em vez de devolver vazio. Quem chama
# é obrigado a decidir o que fazer com o erro, e o `except` distraído deixa de
# ser o caminho de menor resistência.
# ──────────────────────────────────────────────────────────────────────────

class CustodiaIndisponivel(RuntimeError):
    """
    Não deu para determinar com segurança o que pode ir ao cofre.

    Existe para que "não sei" seja um estado próprio, distinto de "nada está
    bloqueado". Quem trata isto tem de fechar: não enviar, não aceitar.
    """


def listar_bloqueios(machine_id: str) -> Set[str]:
    """
    Fingerprints com a custódia desativada pelo admin nesta máquina.

    Levanta `CustodiaIndisponivel` se a consulta falhar. Devolver vazio aqui
    seria dizer "nada bloqueado, pode mandar tudo" — exatamente o contrário do
    que uma falha significa.
    """
    client = _banco()
    if not client:
        raise CustodiaIndisponivel("Banco não configurado")
    try:
        r = (
            client.table("cert_vault_bloqueio")
            .select("fingerprint")
            .eq("machine_id", machine_id)
            .execute()
        )
        return {str(row["fingerprint"]) for row in (r.data or []) if row.get("fingerprint")}
    except Exception as e:
        logger.exception("Falha ao listar bloqueios do cofre")
        raise CustodiaIndisponivel(str(e)) from e


def fingerprints_do_inventario(machine_id: str) -> Set[str]:
    """
    Fingerprints que a máquina reportou na varredura mais recente.

    O agente envia o snapshot (`/api/ingest`) ANTES de sincronizar o cofre no
    mesmo ciclo, então o inventário lido aqui é o desta varredura.

    Certificado vencido fica de fora: não instala, e guardar chave privada que
    não serve para nada é passivo puro. Certificado sem fingerprint idem — o
    scanner não conseguiu lê-lo.
    """
    client = _banco()
    if not client:
        raise CustodiaIndisponivel("Banco não configurado")
    try:
        r = (
            client.table("cert_snapshots")
            .select("items")
            .eq("machine_id", machine_id)
            .order("scanned_at", desc=True)
            .limit(1)
            .execute()
        )
    except Exception as e:
        logger.exception("Falha ao ler o inventário da máquina %s", machine_id)
        raise CustodiaIndisponivel(str(e)) from e

    linhas = r.data or []
    if not linhas:
        # Máquina que ainda não mandou varredura nenhuma. Não é erro: é uma
        # máquina sem certificados conhecidos, e o resultado correto é não
        # autorizar nada até ela se apresentar.
        return set()

    out: Set[str] = set()
    for item in (linhas[0].get("items") or []):
        fp = str(item.get("fingerprint_sha256") or "").strip()
        if not fp:
            continue
        if str(item.get("status") or "").strip().lower() in _STATUS_NAO_CUSTODIAVEL:
            continue
        out.add(fp)
    return out


# Vencido não instala; 'erro' e 'fora_do_padrao' o scanner não conseguiu ler.
# Guardar a chave privada destes é passivo sem contrapartida.
_STATUS_NAO_CUSTODIAVEL = {"expirado", "vencido", "erro", "fora_do_padrao"}


def fingerprints_autorizados(machine_id: str) -> Set[str]:
    """
    O que a máquina pode enviar ao cofre: inventário válido MENOS bloqueados.

    É a lista que o agente consome. O contrato com ele não mudou na inversão —
    ele sempre perguntou "o que posso mandar?" e agiu só sobre a resposta. O
    que mudou foi o que entra na resposta, e é por isso que o `.exe` instalado
    no ANALISESRV não precisou ser recompilado.
    """
    return fingerprints_do_inventario(machine_id) - listar_bloqueios(machine_id)


def reativar_custodia(fingerprint: str, machine_id: str) -> None:
    """
    Devolve o certificado ao cofre: apaga o bloqueio.

    O material volta sozinho na varredura seguinte — o agente passa a receber
    este fingerprint na lista de autorizados e reenvia o PFX. Não há o que
    restaurar aqui, porque o cofre é derivado dos arquivos do ANALISESRV.
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")
    (
        client.table("cert_vault_bloqueio")
        .delete()
        .eq("fingerprint", fingerprint)
        .eq("machine_id", machine_id)
        .execute()
    )


def bloquear_custodia(
    fingerprint: str,
    machine_id: str,
    bloqueado_por: str,
    motivo: Optional[str] = None,
) -> None:
    """
    Tira o certificado do cofre e impede que ele volte.

    **O registro do bloqueio é a parte indispensável.** Sob opt-in bastava
    apagar a autorização e o material: sem autorização, o agente não reenviava.
    Sob opt-out, apagar só o material não resolve nada — o certificado continua
    no inventário, volta a ser autorizado no ciclo seguinte e o PFX sobe de
    novo. Seria um botão que parece funcionar e desfaz a si mesmo em 24 horas.

    O `machine_id` é obrigatório de propósito: sob a chave composta, agir só
    por fingerprint alcançaria todas as máquinas que têm o mesmo certificado.
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")

    client.table("cert_vault_bloqueio").upsert(
        {
            "machine_id": machine_id,
            "fingerprint": fingerprint,
            "motivo": motivo,
            "bloqueado_por": bloqueado_por,
        },
        on_conflict="machine_id,fingerprint",
    ).execute()
    # A autorização legada sai junto: enquanto existir, ela contradiz o
    # bloqueio na trilha, e alguém lendo as duas tabelas veria o certificado
    # como autorizado e bloqueado ao mesmo tempo.
    (
        client.table("cert_vault_optin")
        .delete()
        .eq("fingerprint", fingerprint)
        .eq("machine_id", machine_id)
        .execute()
    )
    # Bloquear sem apagar o material deixaria a chave privada no servidor
    # indefinidamente — o oposto da intenção.
    (
        client.table("cert_pfx_store")
        .delete()
        .eq("fingerprint", fingerprint)
        .eq("machine_id", machine_id)
        .execute()
    )


# ──────────────────────────────────────────────────────────────────────────
# Carteira — quais clientes cada operador pode instalar
#
# É a outra metade do modelo de 15/08, e o inverso da custódia. A custódia
# ABRE por padrão (todo certificado válido entra no cofre, o admin desativa);
# o acesso FECHA por padrão (operador sem atribuição não instala nada). Os
# dois defaults são opostos de propósito: guardar a mais é desperdício,
# atribuir a mais é vazamento.
# ──────────────────────────────────────────────────────────────────────────

# Só `admin` tem alcance sem carteira. O Gestor saiu daqui em 18/08/2026 e
# não voltou: desde o ADR 0001 (01/10/2026) ele alcança "tudo menos as
# Exceções", que é uma carteira — de sinal invertido, mas uma carteira, e o
# Administrador a edita. Ver `documentos_ao_alcance`.
PAPEIS_COM_ALCANCE_TOTAL = ("admin",)
PAPEL_GESTOR = "gestor"
PAPEL_OPERADOR = "user"


class AlcanceIndisponivel(RuntimeError):
    """Não deu para saber quem o Gestor alcança."""


def departamentos_que_lidera(user_id: str) -> Set[str]:
    """
    Departamentos de que esta pessoa é Gestor.

    **Levanta** `AlcanceIndisponivel` em vez de devolver conjunto vazio quando
    a leitura falha. É a mesma escolha de `listar_bloqueios`, e pela mesma
    razão: aqui "vazio" significa *não alcança ninguém*, e uma falha de leitura
    viraria uma recusa que parece decisão — o Gestor veria a porta fechada e
    concluiria que perdeu a permissão, não que o banco não respondeu.
    """
    client = _banco()
    if not client:
        raise AlcanceIndisponivel("Banco não configurado")
    try:
        r = (
            client.table("departamento_lider")
            .select("departamento_id")
            .eq("user_id", user_id)
            .execute()
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha ao ler as lideranças de %s", user_id)
        raise AlcanceIndisponivel(str(e)) from e
    return {str(l["departamento_id"]) for l in (r.data or []) if l.get("departamento_id")}


def pode_gerir(ator_id: str, ator_role: str, alvo_id: str) -> bool:
    """
    O ator pode montar a carteira do alvo? (ADR 0001)

    - Administrador: a de qualquer pessoa — as Atribuições de um Operador e
      as Exceções de um Gestor.
    - Gestor: só Atribuições, e só de Operador que esteja num Departamento
      que ele lidera. Gestor não limita outro Gestor, e não edita a própria
      carteira: a dele é de Exceções, e Exceção só o Administrador registra.
    - Operador: ninguém. Nem a própria.

    Levanta `AlcanceIndisponivel` quando não consegue ler o que precisa, em
    vez de devolver False: "não sei" não é "não pode".
    """
    papel = (ator_role or "").strip().lower()
    if papel in PAPEIS_COM_ALCANCE_TOTAL:
        return True
    if not ator_id or not alvo_id:
        return False
    if str(ator_id) == str(alvo_id):
        return False
    # Não se confere `papel == "gestor"` aqui de propósito: quem lidera É
    # Gestor por derivação (`app/papeis.py`), e a matriz de permissões é quem
    # diz se o papel alcança Carteiras. Esta função cuida só do eixo "de quem".

    meus = departamentos_que_lidera(str(ator_id))
    if not meus:
        return False

    client = _banco()
    if not client:
        raise AlcanceIndisponivel("Banco não configurado")
    try:
        r = (
            client.table("users")
            .select("departamento_id, role")
            .eq("id", str(alvo_id))
            .limit(1)
            .execute()
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha ao ler o departamento de %s", alvo_id)
        raise AlcanceIndisponivel(str(e)) from e

    linhas = r.data or []
    if not linhas:
        return False
    if (linhas[0].get("role") or "").strip().lower() != PAPEL_OPERADOR:
        return False
    dep = linhas[0].get("departamento_id")
    # Operador sem departamento não é alcançado por Gestor nenhum: só o
    # Administrador atribui a ele até ser enquadrado (ADR 0001).
    return bool(dep) and str(dep) in meus


class CarteiraIndisponivel(RuntimeError):
    """
    Não deu para determinar o que este usuário pode instalar.

    Mesma razão de `CustodiaIndisponivel`: "não sei" precisa ser um estado
    próprio. Um `except` que devolvesse carteira vazia negaria acesso — o lado
    seguro —, mas devolvê-la sem distinguir do caso real esconderia uma queda
    de banco atrás de um 403 confuso, e a próxima pessoa a mexer aqui poderia
    "consertar" invertendo o default.
    """


class ForaDaCarteira(PermissionError):
    """Pedido inclui certificado que o solicitante não pode instalar."""

    def __init__(self, documentos_negados: List[str]) -> None:
        self.documentos_negados = documentos_negados
        super().__init__(
            "Certificados fora da sua carteira: " + ", ".join(sorted(documentos_negados))
        )


def so_digitos(documento: Optional[str]) -> str:
    """
    Normaliza CNPJ/CPF para comparação.

    `cert_pfx_store.documento` e o inventário guardam só dígitos, mas nada
    impede alguém de atribuir "33.706.943/0001-93" pela tela. Formatos
    divergentes fariam a carteira nunca casar — sem erro, o operador só nunca
    conseguiria instalar, e ninguém saberia por quê.
    """
    return "".join(c for c in str(documento or "") if c.isdigit())


PRAZO_MAX_DIAS = 700


class PrazoInvalido(ValueError):
    """Prazo recusado; a mensagem vai para a tela."""


def validar_prazo(desde: date, ate: Optional[date], hoje: date) -> None:
    if desde < hoje:
        raise PrazoInvalido("O início não pode ser anterior a hoje.")
    if ate is not None:
        if ate < desde:
            raise PrazoInvalido("O fim não pode ser anterior ao início.")
        if (ate - desde).days > PRAZO_MAX_DIAS:
            raise PrazoInvalido(f"O prazo não pode passar de {PRAZO_MAX_DIAS} dias.")


def _como_data(v: Any) -> Optional[date]:
    if not v:
        return None
    if isinstance(v, datetime):
        return v.date()
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def vigente(linha: Dict[str, Any], hoje: date) -> bool:
    """Chave ausente vale (linha anterior à migration); fim é inclusivo."""
    if (linha.get("origem") or "manual") != "manual":
        return True  # prazo só vale para liberação manual
    desde, ate = _como_data(linha.get("valido_desde")), _como_data(linha.get("valido_ate"))
    return (desde is None or desde <= hoje) and (ate is None or ate >= hoje)


def listar_carteira(user_id: str) -> Set[str]:
    """
    Documentos que este usuário pode instalar.

    Levanta `CarteiraIndisponivel` se a consulta falhar, em vez de devolver
    vazio — ver a docstring da exceção. Só conta liberação dentro do período.
    """
    client = _banco()
    if not client:
        raise CarteiraIndisponivel("Banco não configurado")
    try:
        r = (
            client.table("carteira")
            .select("documento, origem, valido_desde, valido_ate")
            .eq("user_id", user_id)
            .execute()
        )
        hoje = date.today()
        return {
            so_digitos(row.get("documento"))
            for row in (r.data or [])
            if row.get("documento") and vigente(row, hoje)
        }
    except Exception as e:
        logger.exception("Falha ao listar carteira de %s", user_id)
        raise CarteiraIndisponivel(str(e)) from e


# ── Exceções: a carteira do Gestor (ADR 0001, 01/10/2026) ─────────────────
#
# A carteira do Operador é uma lista POSITIVA (Atribuições: começa vazia). A
# do Gestor é uma lista NEGATIVA (Exceções: começa cheia e o Administrador
# retira). Tabela própria em vez de uma coluna `tipo` em `carteira`: as duas
# listas têm sinais opostos, e uma linha "documento X" significando "pode"
# para um papel e "não pode" para outro é o tipo de ambiguidade que um
# `WHERE` esquecido transforma em vazamento.
#
# Foi a terceira regra em dois dias; as duas anteriores (flag
# `acesso_restrito` e carteira cheia na promoção, origem "regra:gestor") estão
# em docs/adr/0001-carteira-por-papel.md, com o motivo de cada descarte.
TABELA_EXCECOES = "carteira_excecao"


def listar_excecoes(user_id: str) -> Set[str]:
    """Documentos que este Gestor NÃO alcança. Levanta `CarteiraIndisponivel`
    em vez de devolver vazio — vazio aqui seria alcance total."""
    client = _banco()
    if not client:
        raise CarteiraIndisponivel("Banco não configurado")
    try:
        r = client.table(TABELA_EXCECOES).select("documento").eq("user_id", user_id).execute()
        return {so_digitos(row.get("documento")) for row in (r.data or []) if row.get("documento")}
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha ao listar as exceções de %s", user_id)
        raise CarteiraIndisponivel(str(e)) from e


def detalhar_excecoes(user_id: str) -> List[Dict[str, Any]]:
    """As Exceções com a trilha: quem retirou o quê, e quando."""
    client = _banco()
    if not client:
        raise CarteiraIndisponivel("Banco não configurado")
    try:
        r = (
            client.table(TABELA_EXCECOES)
            .select("documento, registrado_por_email, registrado_em")
            .eq("user_id", user_id)
            .execute()
        )
        linhas = list(r.data or [])
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha ao detalhar as exceções de %s", user_id)
        raise CarteiraIndisponivel(str(e)) from e
    linhas.sort(key=lambda l: str(l.get("registrado_em") or ""), reverse=True)
    return linhas


def registrar_excecoes(
    user_id: str,
    documentos: List[str],
    registrado_por: Optional[str],
    registrado_por_email: str,
) -> int:
    """Retira documentos do alcance de um Gestor. Devolve quantos foram gravados."""
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")
    linhas = [
        {
            "user_id": user_id,
            "documento": d,
            "registrado_por": registrado_por,
            "registrado_por_email": registrado_por_email,
        }
        for d in (so_digitos(x) for x in documentos) if d
    ]
    if not linhas:
        return 0
    client.table(TABELA_EXCECOES).upsert(linhas, on_conflict="user_id,documento").execute()
    return len(linhas)


def remover_excecao(user_id: str, documento: str) -> None:
    """Devolve um documento ao alcance do Gestor."""
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")
    (
        client.table(TABELA_EXCECOES)
        .delete()
        .eq("user_id", user_id)
        .eq("documento", so_digitos(documento))
        .execute()
    )


def esvaziar_carteira(user_id: str) -> Dict[str, int]:
    """
    Apaga Atribuições e Exceções de uma pessoa. Devolve quantas de cada.

    A carteira nunca guarda estado dormente (ADR 0001): mudar de Papel ou
    Desativar a esvazia. Um Operador promovido perde as Atribuições (a
    carteira nova é de Exceções, e começa sem nenhuma); um Gestor rebaixado
    perde as Exceções e começa como Operador sem nada.
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")
    saida: Dict[str, int] = {}
    for tabela, chave in (("carteira", "atribuicoes"), (TABELA_EXCECOES, "excecoes")):
        r = client.table(tabela).select("documento").eq("user_id", user_id).execute()
        n = len(r.data or [])
        if n:
            client.table(tabela).delete().eq("user_id", user_id).execute()
        saida[chave] = n
    return saida


class TudoMenos:
    """
    O alcance do Gestor: todo documento, menos as Exceções.

    Usa-se como container (`doc in alcance`), igual ao conjunto que o Operador
    recebe. Não é enumerável de propósito: o Gestor alcança também o cliente
    que ainda vai entrar no inventário (regra viva, ADR 0001). Materializar
    "inventário menos exceções" congelaria a foto de agora e perderia o que
    só existe no histórico.
    """

    __slots__ = ("excecoes",)

    def __init__(self, excecoes: Iterable[str]) -> None:
        self.excecoes = frozenset(d for d in (so_digitos(x) for x in excecoes) if d)

    def __contains__(self, documento: object) -> bool:
        d = so_digitos(str(documento or ""))
        # Sem documento não é de ninguém: a mesma regra de `_recortar_pela_carteira`.
        return bool(d) and d not in self.excecoes

    def __bool__(self) -> bool:
        return True

    def __repr__(self) -> str:
        return f"TudoMenos({sorted(self.excecoes)})"


# `None` = alcance total; conjunto = Atribuições do Operador; `TudoMenos` =
# Gestor. Quem consome só precisa de `is None` e de `in`.
Alcance = Optional[Union[Set[str], TudoMenos]]


def documentos_ao_alcance(user_id: str, role: str) -> Alcance:
    """O que esta pessoa pode LER e INSTALAR, em documentos (ADR 0001).

    `None` = alcance total (Administrador). Operador: a própria carteira, as
    Atribuições. Gestor: `TudoMenos` as Exceções que o Administrador registrou
    — ele não depende da carteira de ninguém nem do setor que lidera; liderar
    decide a quem ele ATRIBUI, não o que ele vê.

    O Acessórias (ADR 0005) não recorta o Gestor: o adendo de 23/10 manteve o
    "tudo menos as Exceções" depois da virada.

    Levanta `CarteiraIndisponivel` em vez de devolver vazio: "não consegui ler
    a carteira" não é "não tem carteira".
    """
    papel = (role or "").strip().lower()
    if papel in PAPEIS_COM_ALCANCE_TOTAL:
        return None
    if not user_id:
        return set()
    if papel == PAPEL_GESTOR:
        return TudoMenos(listar_excecoes(user_id))
    return set(listar_carteira(user_id))


def documentos_dos_certificados(certificate_ids: List[str]) -> Dict[str, str]:
    """
    Mapa `id do certificado -> documento`, para conferir contra a carteira.

    Certificado ausente do cofre não aparece no mapa; quem chama trata isso
    como negado, não como permitido.
    """
    client = _banco()
    if not client:
        raise CarteiraIndisponivel("Banco não configurado")
    try:
        r = (
            client.table("cert_pfx_store")
            .select("id, documento")
            .in_("id", certificate_ids)
            .execute()
        )
        return {str(row["id"]): so_digitos(row.get("documento")) for row in (r.data or [])}
    except Exception as e:
        logger.exception("Falha ao resolver documentos dos certificados")
        raise CarteiraIndisponivel(str(e)) from e


def assegurar_carteira(user_id: str, role: str, certificate_ids: List[str]) -> None:
    """
    Barreira de servidor do acesso. Levanta se algum certificado estiver fora.

    **Toda rota que cria um token de instalação precisa chamar isto.** Hoje são
    duas — a que enfileira para o agente e a que gera o download avulso — e
    `tests/test_carteira.py` percorre o código para falhar se alguma rota nova
    esquecer. Esconder ou desabilitar na tela é conveniência; a barreira é aqui.

    Só `admin` tem alcance total. O Gestor instala tudo menos as Exceções e o
    Operador só as Atribuições (ADR 0001) — o mesmo `documentos_ao_alcance`
    das telas: ver e instalar são um direito só.

    Certificado sem documento é negado a quem não tem alcance total: não há
    como saber de quem ele é, logo não há como dizer que está na carteira de
    alguém.
    """
    carteira = documentos_ao_alcance(user_id, role)
    if carteira is None:
        return
    documentos = documentos_dos_certificados(certificate_ids)

    negados: List[str] = []
    for cid in certificate_ids:
        doc = documentos.get(str(cid))
        if not doc or doc not in carteira:
            # Devolve o documento quando existe (o operador reconhece o
            # cliente); sem documento, identifica pelo id do certificado.
            negados.append(doc or f"certificado {cid}")

    if negados:
        raise ForaDaCarteira(negados)


# Motivos pelos quais um certificado do inventário não pode ser instalado.
# A ordem em que são avaliados importa: o motivo mostrado deve ser o mais
# fundamental, não o primeiro que a consulta encontrar. De nada adianta dizer
# "fora da sua carteira" sobre um certificado vencido — resolver a carteira não
# tornaria aquele instalável.
ESTADO_OK = "ok"
ESTADO_VENCIDO = "vencido"
ESTADO_ILEGIVEL = "ilegivel"
ESTADO_BLOQUEADO = "bloqueado"
ESTADO_FORA_DA_CARTEIRA = "fora_da_carteira"
ESTADO_NAO_ENVIADO = "nao_enviado"


def estado_de_instalabilidade(
    machine_id: str, user_id: str, role: str
) -> Dict[str, Dict[str, Any]]:
    """
    Para cada certificado do inventário desta máquina: dá para instalar, e se
    não, por quê.

    Uma chamada só, porque a tela precisa das quatro fontes cruzadas — o
    inventário, os bloqueios, o cofre e a carteira de quem está olhando — e
    fazer esse cruzamento no cliente espalharia a regra por dois lugares. A
    barreira de verdade continua em `assegurar_carteira`; isto existe para a
    tela não convidar o usuário a um erro que o servidor vai recusar depois.

    Levanta `CustodiaIndisponivel`/`CarteiraIndisponivel` em vez de degradar:
    uma tela que, na dúvida, marca tudo como instalável é pior que uma tela que
    diz "não consegui verificar".
    """
    client = _banco()
    if not client:
        raise CustodiaIndisponivel("Banco não configurado")

    try:
        r = (
            client.table("cert_snapshots")
            .select("items")
            .eq("machine_id", machine_id)
            .order("scanned_at", desc=True)
            .limit(1)
            .execute()
        )
    except Exception as e:
        raise CustodiaIndisponivel(str(e)) from e

    linhas = r.data or []
    itens = (linhas[0].get("items") or []) if linhas else []

    bloqueados = listar_bloqueios(machine_id)
    no_cofre = {c.fingerprint: c.id for c in list_available_pfx(machine_id=machine_id)}

    # Mesmo alcance da leitura e de `assegurar_carteira`.
    alcance = documentos_ao_alcance(user_id, role)
    alcance_total = alcance is None
    carteira: Any = alcance if alcance is not None else set()

    agora = datetime.now(timezone.utc)

    def _vencido_pela_data(valor: Any) -> bool:
        # O snapshot só diz "expirado" na próxima ingestão; a data já basta.
        try:
            d = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return False
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)) < agora

    out: Dict[str, Dict[str, Any]] = {}
    for item in itens:
        fp = str(item.get("fingerprint_sha256") or "").strip()
        if not fp:
            # Sem fingerprint não há o que instalar nem como identificar a
            # linha; a tela mostra pelo status do próprio inventário.
            continue

        status = str(item.get("status") or "").strip().lower()
        doc = so_digitos(item.get("documento_numero"))

        if status in ("expirado", "vencido") or (item.get("not_after") and _vencido_pela_data(item.get("not_after"))):
            estado = ESTADO_VENCIDO
        elif status in ("erro", "fora_do_padrao"):
            estado = ESTADO_ILEGIVEL
        elif fp in bloqueados:
            estado = ESTADO_BLOQUEADO
        elif not alcance_total and (not doc or doc not in carteira):
            estado = ESTADO_FORA_DA_CARTEIRA
        elif fp not in no_cofre:
            # Sob custódia e permitido, mas o agente ainda não subiu o material.
            # É estado transitório — some no próximo ciclo — e precisa ser dito,
            # senão a linha parece indevidamente bloqueada.
            estado = ESTADO_NAO_ENVIADO
        else:
            estado = ESTADO_OK

        out[fp] = {"id": no_cofre.get(fp), "estado": estado}

    return out


def detalhar_carteira(user_id: str) -> List[Dict[str, Any]]:
    """
    A carteira com a trilha: o que foi atribuído, por quem e quando.

    `listar_carteira` devolve só os documentos porque é o que a barreira
    precisa — e barreira tem de ser rápida. Aqui é a tela: quem concedeu o quê
    é a única forma de reconstruir o que houve se uma conta for comprometida.
    Mostrar isso é o que torna a trilha útil em vez de decorativa.
    """
    client = _banco()
    if not client:
        raise CarteiraIndisponivel("Banco não configurado")
    try:
        r = (
            client.table("carteira")
            .select("documento, atribuido_por_email, atribuido_em, origem, valido_desde, valido_ate")
            .eq("user_id", user_id)
            .execute()
        )
        linhas = list(r.data or [])
    except Exception as e:
        logger.exception("Falha ao detalhar carteira de %s", user_id)
        raise CarteiraIndisponivel(str(e)) from e

    linhas.sort(key=lambda l: str(l.get("atribuido_em") or ""), reverse=True)
    return linhas


def vencimentos_por_documento() -> Dict[str, str]:
    """documento -> maior `not_after` (ISO) do cofre. Falha devolve {}."""
    client = _banco()
    if not client:
        return {}
    try:
        linhas = client.table("cert_pfx_store").select("documento, not_after").execute().data or []
    except Exception:
        logger.exception("Falha ao ler os vencimentos do cofre")
        return {}
    saida: Dict[str, str] = {}
    for l in linhas:
        d, v = so_digitos(l.get("documento")), l.get("not_after")
        if d and v and str(v) > saida.get(d, ""):
            saida[d] = str(v)
    return saida


def universo_de_documentos(machine_id: Optional[str] = None) -> List[Dict[str, str]]:
    """
    Documentos que existem para atribuir, com o nome do titular.

    Sai do **inventário**, não do cofre: um certificado pode estar
    legitimamente fora do cofre agora (o agente ainda não enviou, ou a custódia
    foi desativada) e ainda assim fazer sentido pré-atribuir. Restringir ao
    cofre faria a carteira depender do ciclo do agente.

    O nome do titular vai junto porque ninguém escolhe cliente por CNPJ de
    cabeça — e uma lista de 488 números seria inutilizável.
    """
    client = _banco()
    if not client:
        return []
    try:
        q = client.table("cert_snapshots").select("items")
        if machine_id:
            q = q.eq("machine_id", machine_id)
        r = q.order("scanned_at", desc=True).limit(1).execute()
    except Exception:
        logger.exception("Falha ao ler o universo de documentos")
        return []

    linhas = r.data or []
    if not linhas:
        return []

    por_doc: Dict[str, str] = {}
    for item in (linhas[0].get("items") or []):
        doc = so_digitos(item.get("documento_numero"))
        if not doc:
            continue
        nome = str(item.get("nome") or item.get("display_name") or "").strip()
        # Fica o nome mais longo: costuma ser a razão social completa, e é o
        # que a pessoa reconhece.
        if len(nome) > len(por_doc.get(doc, "")):
            por_doc[doc] = nome

    return [
        {"documento": d, "nome": por_doc[d]}
        for d in sorted(por_doc, key=lambda x: (por_doc[x] or "").lower())
    ]


def _historico_manual(
    client: Any, user_id: str, documentos: List[str], movimento: str,
    por_id: Optional[str], por_email: str, origem: str = "manual",
) -> None:
    """Registra a movimentação manual. Falha aqui não desfaz a carteira: a
    mudança já feita é o que o usuário pediu; o erro fica no log."""
    if not documentos:
        return
    try:
        r = client.table("users").select("email").eq("id", user_id).execute()
        email = ((r.data or [{}])[0].get("email")) or ""
        client.table("carteira_historico").insert([
            {"user_id": user_id, "user_email": email, "documento": d, "movimento": movimento,
             "origem": origem, "feito_por": por_id, "feito_por_email": por_email}
            for d in documentos
        ]).execute()
    except Exception:
        logger.exception("Falha ao gravar o histórico da carteira")


def atribuir_carteira(
    user_id: str,
    documentos: List[str],
    atribuido_por: Optional[str],
    atribuido_por_email: str,
    valido_desde: Optional[date] = None,
    valido_ate: Optional[date] = None,
    hoje: Optional[date] = None,
    preservar_existentes: bool = False,
) -> int:
    """Acrescenta documentos à carteira. Devolve quantos foram gravados.

    Linha que já veio de outra origem (Acessórias) não é regravada: o prazo
    manual não pode virar vencimento de uma liberação sincronizada.
    `preservar_existentes` (planilha, que não traz prazo) pula também as manuais.
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")

    hoje = hoje or date.today()
    desde = valido_desde or hoje
    validar_prazo(desde, valido_ate, hoje)

    docs = [d for d in dict.fromkeys(so_digitos(x) for x in documentos) if d]
    if not docs:
        return 0
    existentes = {
        l["documento"]: (l.get("origem") or "manual")
        for l in (client.table("carteira").select("documento,origem").eq("user_id", user_id).execute().data or [])
    }
    docs = [d for d in docs if d not in existentes] if preservar_existentes else [d for d in docs if existentes.get(d, "manual") == "manual"]
    if not docs:
        return 0

    client.table("carteira").upsert(
        [
            {
                "user_id": user_id,
                "documento": d,
                "atribuido_por": atribuido_por,
                "atribuido_por_email": atribuido_por_email,
                "valido_desde": desde.isoformat(),
                "valido_ate": valido_ate.isoformat() if valido_ate else None,
            }
            for d in docs
        ],
        on_conflict="user_id,documento",
    ).execute()
    _historico_manual(client, user_id, [d for d in docs if d not in existentes], "entrada", atribuido_por, atribuido_por_email)
    return len(docs)


def remover_da_carteira(user_id: str, documento: str, por_id: Optional[str] = None, por_email: str = "") -> None:
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")
    d = so_digitos(documento)
    r = client.table("carteira").delete().eq("user_id", user_id).eq("documento", d).execute()
    if r.data:
        _historico_manual(client, user_id, [d], "saida", por_id, por_email)


def expirar_prazos(hoje: Optional[date] = None) -> int:
    """Apaga as liberações manuais cujo prazo acabou (fim inclusivo) e queima
    os tokens pendentes de quem perdeu algo. Erro numa linha não para as outras."""
    client = _banco()
    if not client:
        return 0
    hoje = hoje or date.today()
    rows = (client.table("carteira").select("user_id, documento, valido_ate")
            .eq("origem", "manual").is_("valido_ate", "not.null").execute().data or [])
    saiu: Dict[str, List[str]] = {}
    for r in rows:
        ate = _como_data(r.get("valido_ate"))
        if ate is None or ate >= hoje:
            continue
        try:
            # Refiltra no DELETE: se renovaram entre o select e aqui, nada some.
            apagou = (client.table("carteira").delete().eq("user_id", r["user_id"]).eq("documento", r["documento"])
                      .eq("origem", "manual").lt("valido_ate", hoje.isoformat()).execute().data)
        except Exception:
            logger.exception("Falha ao expirar %s de %s", r["documento"], r["user_id"])
            continue
        if not apagou:
            continue
        saiu.setdefault(r["user_id"], []).append(r["documento"])
    for uid, docs in saiu.items():
        _historico_manual(client, uid, docs, "saida", None, "prazo", origem="prazo")
        revogar_tokens_pendentes(uid)
    return sum(len(d) for d in saiu.values())


# ──────────────────────────────────────────────────────────────────────────
# Nome do arquivo baixado
#
# O `{token}` NÃO é decoração: o instalador avulso lê o token do próprio
# `argv[0]`. O binário é o mesmo para todo download — de propósito, para poder
# ser assinado uma vez e acumular reputação no SmartScreen —, então o nome do
# arquivo é o único canal por onde o token viaja até ele.
#
# Um template sem `{token}` produz um executável que abre, não encontra token
# nenhum e não instala nada. E o sintoma aparece na máquina do usuário final,
# a um agente e um servidor de distância de quem editou o campo.
# ──────────────────────────────────────────────────────────────────────────

# O nome do arquivo baixado saiu em 23/08/2026 com o instalador avulso.
# `TEMPLATE_NOME_PADRAO`, `validar_template_nome` e `montar_nome_do_arquivo`
# existiam para pôr o token no NOME do .exe — o modelo Ninite, que permitia
# assinar o binário uma vez. Sem .exe servido pelo portal, não há nome a
# montar.
# ──────────────────────────────────────────────────────────────────────────
# Diagnóstico do cofre e das chaves
#
# Escrito depois do incidente de 15/08/2026: a CERT_ENCRYPTION_KEY foi trocada
# no painel da Vercel sem passar pela rotação, e TODO o conteúdo do cofre virou
# lixo cifrado. Nada na interface disse isso. Descobriu-se por um `InvalidTag`
# no meio de outra investigação, e o caminho documentado para consertar
# (CERT_ENCRYPTION_KEY_V<n>) estava ele próprio quebrado.
#
# O que segue existe para que a próxima rotação seja vista, não descoberta.
# ──────────────────────────────────────────────────────────────────────────

def diagnostico_do_cofre() -> Dict[str, Any]:
    """Números do cofre, agrupados pelo que costuma dar errado."""
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")

    r = (
        client.table("cert_pfx_store")
        .select("machine_id, key_version, password_key_version, aad_version, updated_at, pfx_password_enc, pfx_password")
        .execute()
    )
    linhas = r.data or []

    por_maquina: Dict[str, int] = {}
    por_versao: Dict[str, int] = {}
    senhas_por_versao: Dict[str, int] = {}
    sem_senha = 0
    senha_em_claro = 0
    sem_aad = 0
    para_recifrar = 0
    ultimo = None
    for row in linhas:
        por_maquina[str(row.get("machine_id") or "?")] = (
            por_maquina.get(str(row.get("machine_id") or "?"), 0) + 1
        )
        v = str(row.get("key_version") if row.get("key_version") is not None else "?")
        por_versao[v] = por_versao.get(v, 0) + 1
        if not row.get("pfx_password_enc"):
            sem_senha += 1
        else:
            # Linha anterior à migração do lote 8 não tem a coluna: vale 1.
            pv = str(row.get("password_key_version") or 1)
            senhas_por_versao[pv] = senhas_por_versao.get(pv, 0) + 1
        if row.get("pfx_password"):
            senha_em_claro += 1
        if int(row.get("aad_version") or 0) < AAD_VERSAO_ATUAL:
            sem_aad += 1
        if precisa_recifrar(row):
            para_recifrar += 1
        u = row.get("updated_at")
        if u and (ultimo is None or u > ultimo):
            ultimo = u

    try:
        b = client.table("cert_vault_bloqueio").select("fingerprint").execute()
        bloqueios = len(b.data or [])
    except Exception:
        logger.exception("Falha ao contar bloqueios")
        bloqueios = None

    return {
        "total": len(linhas),
        "por_maquina": por_maquina,
        "por_key_version": por_versao,
        "ultimo_upload": ultimo,
        # Foi a causa ÚNICA das seis falhas de instalação registradas em
        # produção: "Senha ausente no cofre". Sem este número, descobrir isso
        # exigiu ler o agent.log de uma máquina remota.
        "sem_senha_cifrada": sem_senha,
        # Deve ser sempre zero. A coluna antiga guardava a senha sob a MESMA
        # chave do PFX, o que um vazamento entregava junto.
        "senha_em_claro": senha_em_claro,
        "bloqueios": bloqueios,
        # Lote 8: senhas por versão de chave (#19), linhas no envelope antigo
        # sem dados associados (#55) e quantas 'Recifrar cofre' ainda tocaria.
        "senhas_por_key_version": senhas_por_versao,
        "sem_aad": sem_aad,
        "para_recifrar": para_recifrar,
    }


def diagnostico_das_chaves() -> Dict[str, Any]:
    """
    Quais versões de chave existem, quais estão configuradas, e quais faltam.

    O campo que importa é `versoes_sem_chave`: versão com linhas vivas no cofre
    e sem chave no ambiente significa material **indecifrável agora**. É
    exatamente o estado em que o cofre ficou em 15/08, e ninguém viu.
    """
    from app import config

    diag = diagnostico_do_cofre()

    def _bloco(em_vigor: int, nome_em_vigor: str, prefixo: str, por_versao: Dict[str, int]) -> Dict[str, Any]:
        no_cofre = {int(v) for v in por_versao if str(v).isdigit()}
        configuradas = {em_vigor} if (getattr(config, nome_em_vigor, "") or "").strip() else set()
        for nome in dir(config):
            if nome.startswith(prefixo) and nome[len(prefixo):].isdigit():
                if (getattr(config, nome, "") or "").strip():
                    configuradas.add(int(nome[len(prefixo):]))
        return {
            "versao_corrente": em_vigor,
            "versoes_configuradas": sorted(configuradas),
            "versoes_no_cofre": sorted(no_cofre),
            "versoes_sem_chave": sorted(no_cofre - configuradas),
            "linhas_por_versao": por_versao,
        }

    pfx = _bloco(versao_corrente(), "CERT_ENCRYPTION_KEY", "CERT_ENCRYPTION_KEY_V", diag["por_key_version"])
    # Lote 8 (#19): a senha tem versão própria e bloco próprio no diagnóstico —
    # senha em versão sem chave é tão indecifrável quanto o PFX.
    pfx["senha"] = _bloco(
        versao_corrente_senha(), "CERT_PASSWORD_ENCRYPTION_KEY", "CERT_PASSWORD_ENCRYPTION_KEY_V",
        diag["senhas_por_key_version"],
    )
    pfx["linhas_para_recifrar"] = diag["para_recifrar"]
    pfx["exige_aad"] = bool(getattr(config, "COFRE_EXIGE_AAD", False))
    return pfx


def descrever_falha_de_decifra(e: BaseException) -> str:
    """Motivo legível para uma falha de decifra do cofre.

    `InvalidTag` — o erro de chave errada do AES-GCM — tem `str()` VAZIO. Em
    20/09/2026 a tela de revalidação mostrou `ok: false` com motivo em branco,
    e o agente da estação recebeu "Erro interno ao montar bundle": o cofre
    inteiro estava indecifrável porque a chave do servidor não era a que o
    cifrou, e nada dizia isso.
    """
    nome = type(e).__name__
    if nome == "InvalidTag":
        return (
            "InvalidTag: a chave configurada não decifra este registro — "
            "CERT_ENCRYPTION_KEY não é a que cifrou o cofre (ou o registro foi alterado)."
        )
    texto = str(e).strip()
    return f"{nome}: {texto}" if texto else nome


def descrever_falha_de_decifra_da_senha(e: BaseException) -> str:
    """Mesma coisa para a senha, que tem chave própria (#19)."""
    nome = type(e).__name__
    if nome == "InvalidTag":
        return (
            "InvalidTag: a chave configurada não decifra a senha deste registro — "
            "CERT_PASSWORD_ENCRYPTION_KEY não é a que a cifrou (ou o registro foi alterado)."
        )
    texto = str(e).strip()
    return f"{nome}: {texto}" if texto else nome


def revalidar_cofre() -> List[Dict[str, Any]]:
    """
    Tenta decifrar UM PFX de cada `key_version` e reporta o que aconteceu.

    Contar linhas não prova nada: em 15/08 o cofre tinha uma linha íntegra, com
    todos os campos preenchidos, e completamente indecifrável. A única prova de
    que a chave certa está no ambiente é decifrar de fato. Uma amostra por
    versão basta — todas as linhas de uma versão usam a mesma chave.
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")

    versoes = [
        int(v) for v in diagnostico_do_cofre()["por_key_version"] if str(v).isdigit()
    ]

    out: List[Dict[str, Any]] = []
    for versao in sorted(versoes):
        amostra = (
            client.table("cert_pfx_store")
            .select("*")
            .eq("key_version", versao)
            .limit(1)
            .execute()
        )
        linhas = amostra.data or []
        if not linhas:
            continue
        row = linhas[0]
        try:
            dados = decifrar_pfx_da_linha(row)
            ok, detalhe = True, f"{len(dados)} bytes decifrados"
        except Exception as e:  # noqa: BLE001
            ok, detalhe = False, descrever_falha_de_decifra(e)
        # Lote 8 (#19): a senha tem chave própria e versão própria; provar só o
        # PFX deixava a chave da senha sem prova nenhuma — e foi ela a causa
        # das seis falhas de instalação registradas em produção.
        senha_ok: Optional[bool] = None
        if row.get("pfx_password_enc"):
            try:
                decifrar_senha_da_linha(row)
                senha_ok = True
                detalhe += "; senha decifrada"
            except Exception as e:  # noqa: BLE001
                senha_ok = False
                detalhe += "; senha: " + descrever_falha_de_decifra_da_senha(e)
        out.append(
            {
                "key_version": versao,
                "ok": ok,
                "senha_ok": senha_ok,
                "aad_version": int(row.get("aad_version") or 0),
                "detalhe": detalhe,
                "fingerprint_amostra": str(row.get("fingerprint") or "")[:16],
            }
        )
    return out


def recifrar_cofre(limite: int = 500) -> Dict[str, Any]:
    """
    Reprocessa as linhas fora do estado em vigor (#42, #19, #55): decifra com a
    chave da versão gravada e recifra com as chaves em vigor, com AAD, gravando
    `key_version`, `password_key_version` e `aad_version` novos.

    Regras que valem mais que a velocidade:

    * Uma linha só é regravada depois de PFX e senha terem sido decifrados
      com sucesso. Linha ilegível fica exatamente como está e é reportada —
      apagar ou sobrescrever material que não se provou legível é o incidente
      de 15/08 de novo, agora por mão própria.
    * `limite` por chamada: cada linha é uma decifra e uma cifra de AES-GCM
      (rápido), mas o UPDATE é uma ida ao banco; a tela chama de novo enquanto
      `restantes` > 0.
    * Idempotente: linha já em vigor não é candidata.

    É por aqui que uma rotação de chave se completa: quando `restantes` chega
    a zero, nenhuma linha depende mais da chave antiga, e o operador pode
    apagar `CERT_ENCRYPTION_KEY_V<n>` / `CERT_PASSWORD_ENCRYPTION_KEY_V<n>`.
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")

    todas = client.table("cert_pfx_store").select("*").execute().data or []
    candidatas = [row for row in todas if precisa_recifrar(row)]
    recifradas = 0
    falhas: List[Dict[str, str]] = []
    versao_pfx = versao_corrente()
    versao_senha = versao_corrente_senha()
    agora = datetime.now(timezone.utc).isoformat()

    for row in candidatas[: max(0, int(limite))]:
        fp = str(row.get("fingerprint") or "")
        maq = str(row.get("machine_id") or "")
        try:
            pfx_bytes = decifrar_pfx_da_linha(row)
        except Exception as e:  # noqa: BLE001
            falhas.append({"fingerprint": fp[:16], "machine_id": maq, "motivo": descrever_falha_de_decifra(e)})
            continue
        try:
            senha = decifrar_senha_da_linha(row)
        except Exception as e:  # noqa: BLE001
            falhas.append({"fingerprint": fp[:16], "machine_id": maq,
                           "motivo": "senha: " + descrever_falha_de_decifra_da_senha(e)})
            continue

        ct, iv, tag = encrypt_pfx_at_rest(pfx_bytes, aad=aad_do_pfx(maq, fp, versao_pfx))
        campos: Dict[str, Any] = {
            "encrypted_pfx": ct, "pfx_iv": iv, "pfx_auth_tag": tag,
            "key_version": versao_pfx,
            "aad_version": AAD_VERSAO_ATUAL,
            "updated_at": agora,
        }
        if senha is not None:
            pct, piv, ptag = encrypt_password_at_rest(senha, aad=aad_da_senha(maq, fp, versao_senha))
            campos.update({
                "pfx_password_enc": pct, "pfx_password_iv": piv, "pfx_password_tag": ptag,
                "password_key_version": versao_senha,
            })
        try:
            client.table("cert_pfx_store").update(campos).eq("id", row["id"]).execute()
        except Exception as e:  # noqa: BLE001
            logger.exception("Falha ao regravar linha recifrada do cofre")
            falhas.append({"fingerprint": fp[:16], "machine_id": maq, "motivo": f"gravação: {type(e).__name__}"})
            continue
        recifradas += 1

    if recifradas:
        logger.warning("Cofre: %d registro(s) recifrado(s) para PFX v%d / senha v%d com AAD.",
                       recifradas, versao_pfx, versao_senha)
    return {
        "candidatas": len(candidatas),
        "recifradas": recifradas,
        "falhas": falhas,
        "restantes": len(candidatas) - recifradas,
        "versao_pfx": versao_pfx,
        "versao_senha": versao_senha,
    }


# ──────────────────────────────────────────────────────────────────────────
# Validade do token e retenção do log
# ──────────────────────────────────────────────────────────────────────────

TTL_TOKEN_MIN = 1
TTL_TOKEN_MAX = 1440   # 24h


def ttl_do_token() -> int:
    """
    Minutos de validade do token de instalação.

    A configuração vence o ambiente; zero significa "usar o padrão do
    ambiente", não "expirar na hora". Os limites existem porque os dois
    extremos machucam: abaixo de um minuto o usuário perde a janela enquanto
    lê a tela, e acima de um dia o link fica vivo numa caixa de e-mail muito
    depois de ter servido.

    Nunca levanta: um token com validade padrão é melhor que uma instalação
    recusada porque a configuração estava ilegível.
    """
    try:
        from app.settings_state import load_settings

        valor = int(load_settings().install_token_ttl_min or 0)
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao ler o TTL configurado; usando o do ambiente")
        valor = 0

    if valor <= 0:
        valor = config.CERT_INSTALL_TOKEN_TTL_MIN
    return max(TTL_TOKEN_MIN, min(TTL_TOKEN_MAX, valor))


# ──────────────────────────────────────────────────────────────────────────
# Expurgo do cofre
#
# Até 16/08/2026 a custódia tinha só metade da proteção: certificado vencido
# não ENTRAVA no cofre, mas nada TIRAVA o que já estava lá quando venceu. Dois
# certificados vencidos em 15/08 seguiam com a chave privada guardada.
#
# Os dois gatilhos têm riscos opostos, e por isso são tratados de formas
# diferentes:
#
#   VENCIDO é seguro — a data está na própria linha, não depende de mais nada
#   estar correto. Apaga na hora.
#
#   REMOVIDO DA PASTA é perigoso — apagar por ausência no inventário significa
#   que uma varredura que falhe pela metade apagaria chaves em massa. É a mesma
#   armadilha de falha-aberta da etapa 2b, agora na direção destrutiva. Daí as
#   três guardas abaixo e o prazo de carência.
#
# Atenua o risco o fato de o cofre ser derivado: se o arquivo ainda existir na
# origem, a varredura seguinte o traz de volta. Mas "dá para refazer" não é
# desculpa para apagar por engano — o reenvio custa uma janela de indisponi-
# bilidade e 5 MB de tráfego.
# ──────────────────────────────────────────────────────────────────────────

# Varredura mais velha que isto não serve para decidir ausência: o agente pode
# estar parado, e o inventário dele é de outra era.
MAX_HORAS_VARREDURA = 36

# Queda brusca entre duas varreduras seguidas = varredura suspeita. Uma pasta
# temporariamente inacessível reporta poucos itens sem erro nenhum.
QUEDA_SUSPEITA_PCT = 30

# Ausência precisa persistir. Uma varredura ruim isolada não apaga nada.
CARENCIA_AUSENCIA_DIAS = 3


def expurgar_cofre(machine_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Tira do cofre a chave que não faz mais sentido guardar.

    Devolve o que fez **e o que deixou de fazer, com o motivo** — um expurgo
    que se recusa a agir em silêncio seria indistinguível de um expurgo
    quebrado, e é justamente nas varreduras suspeitas que ele não age.
    """
    client = _banco()
    if not client:
        return {"executado": False, "motivo": "Banco não configurado"}

    agora = datetime.now(timezone.utc)
    resultado: Dict[str, Any] = {"executado": True, "vencidos_apagados": 0, "maquinas": []}

    # ── 1. Vencidos ────────────────────────────────────────────────────────
    # Sem guarda nenhuma de propósito: a validade é intrínseca à linha.
    try:
        alvo = client.table("cert_pfx_store").select("id, fingerprint, machine_id, not_after, documento, nome_titular")
        if machine_id:
            alvo = alvo.eq("machine_id", machine_id)
        linhas = alvo.execute().data or []
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha ao listar o cofre para expurgo")
        return {"executado": False, "motivo": str(e)}

    def _venceu(valor: Any) -> bool:
        if not valor:
            # Sem data não dá para afirmar que venceu. Não apaga: na dúvida,
            # guardar a mais é desperdício; apagar a mais é perda.
            return False
        try:
            d = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
            if not d.tzinfo:
                d = d.replace(tzinfo=timezone.utc)
            return d < agora
        except (ValueError, TypeError):
            return False

    for linha in [l for l in linhas if _venceu(l.get("not_after"))]:
        try:
            _registrar_saida(client, linha, "vencido", agora)
            client.table("cert_pfx_store").delete().eq("id", linha["id"]).execute()
            resultado["vencidos_apagados"] += 1
        except Exception:  # noqa: BLE001
            logger.exception("Falha ao apagar vencido %s do cofre", linha.get("fingerprint"))

    # ── 2. Removidos da pasta ──────────────────────────────────────────────
    maquinas = {str(l.get("machine_id") or "") for l in linhas if l.get("machine_id")}
    if machine_id:
        maquinas = {machine_id}

    for maq in sorted(maquinas):
        resultado["maquinas"].append(_conciliar_ausentes(client, maq, agora))

    return resultado


def _registrar_saida(client: Any, linha: Dict[str, Any], motivo: str, agora: datetime) -> None:
    """Guarda que este certificado era do escritório antes de a linha sumir do
    cofre: a regra "Saiu da pasta" da remoção (app/remocao.py) depende disso.
    Só impressão digital, documento e titular. Falhar aqui não impede apagar:
    a chave privada sair do cofre importa mais."""
    try:
        client.table("cert_acervo_saida").upsert({
            "fingerprint": str(linha.get("fingerprint") or "").lower(),
            "documento": linha.get("documento"), "nome_titular": linha.get("nome_titular"),
            "motivo": motivo, "saiu_em": agora.isoformat(),
        }, on_conflict="fingerprint").execute()
    except Exception:  # noqa: BLE001
        logger.exception("Falha ao registrar a saída de %s do cofre", str(linha.get("fingerprint") or "")[:12])


def _conciliar_ausentes(client: Any, maq: str, agora: datetime) -> Dict[str, Any]:
    """
    Marca, desmarca e apaga por ausência — com as três guardas.

    Separada porque a lógica de guarda é o que importa aqui, e misturá-la ao
    expurgo de vencidos esconderia que só uma das duas metades é arriscada.
    """
    saida: Dict[str, Any] = {"machine_id": maq}
    try:
        snaps = (
            client.table("cert_snapshots")
            .select("items, scanned_at")
            .eq("machine_id", maq)
            .order("scanned_at", desc=True)
            .limit(2)
            .execute()
        ).data or []
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha ao ler varreduras de %s", maq)
        return {**saida, "agiu": False, "motivo": str(e)}

    if not snaps:
        return {**saida, "agiu": False, "motivo": "sem varredura para esta máquina"}

    # GUARDA 1 — varredura recente.
    quando = snaps[0].get("scanned_at")
    try:
        d = datetime.fromisoformat(str(quando).replace("Z", "+00:00"))
        if not d.tzinfo:
            d = d.replace(tzinfo=timezone.utc)
        horas = (agora - d).total_seconds() / 3600
    except (ValueError, TypeError):
        return {**saida, "agiu": False, "motivo": "varredura sem data legível"}

    if horas > MAX_HORAS_VARREDURA:
        return {
            **saida, "agiu": False,
            "motivo": f"última varredura há {horas:.0f}h — agente pode estar parado",
        }

    atuais = {
        str(i.get("fingerprint_sha256") or "")
        for i in (snaps[0].get("items") or [])
        if i.get("fingerprint_sha256")
    }

    # GUARDA 2 — inventário vazio nunca apaga. Uma pasta inacessível reporta
    # zero itens sem erro nenhum, e isso limparia o cofre inteiro.
    if not atuais:
        return {**saida, "agiu": False, "motivo": "inventário vazio — recusando agir"}

    # GUARDA 3 — queda brusca entre varreduras seguidas.
    if len(snaps) > 1:
        anteriores = len([i for i in (snaps[1].get("items") or []) if i.get("fingerprint_sha256")])
        if anteriores and len(atuais) < anteriores * (1 - QUEDA_SUSPEITA_PCT / 100):
            return {
                **saida, "agiu": False,
                "motivo": (
                    f"inventário caiu de {anteriores} para {len(atuais)} — "
                    "varredura suspeita, nada foi apagado"
                ),
            }

    try:
        no_cofre = (
            client.table("cert_pfx_store")
            .select("id, fingerprint, ausente_desde, documento, nome_titular")
            .eq("machine_id", maq)
            .execute()
        ).data or []
    except Exception as e:  # noqa: BLE001
        return {**saida, "agiu": False, "motivo": str(e)}

    marcados = desmarcados = apagados = 0
    limite = agora - timedelta(days=CARENCIA_AUSENCIA_DIAS)

    for linha in no_cofre:
        fp = str(linha.get("fingerprint") or "")
        ausente = linha.get("ausente_desde")

        if fp in atuais:
            # Reapareceu: zera o relógio. Sem isto, um certificado que sumisse
            # por um dia e voltasse seria apagado depois, já presente.
            if ausente:
                client.table("cert_pfx_store").update({"ausente_desde": None}).eq(
                    "id", linha["id"]
                ).execute()
                desmarcados += 1
            continue

        if not ausente:
            client.table("cert_pfx_store").update(
                {"ausente_desde": agora.isoformat()}
            ).eq("id", linha["id"]).execute()
            marcados += 1
            continue

        try:
            d = datetime.fromisoformat(str(ausente).replace("Z", "+00:00"))
            if not d.tzinfo:
                d = d.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
        if d <= limite:
            _registrar_saida(client, linha, "saiu da pasta", agora)
            client.table("cert_pfx_store").delete().eq("id", linha["id"]).execute()
            apagados += 1

    return {
        **saida,
        "agiu": True,
        "no_inventario": len(atuais),
        "marcados_ausentes": marcados,
        "reapareceram": desmarcados,
        "apagados_por_ausencia": apagados,
        "carencia_dias": CARENCIA_AUSENCIA_DIAS,
    }


def expurgar_install_log(dias: Optional[int] = None) -> Dict[str, Any]:
    """
    Apaga registros de `install_log` mais antigos que a retenção configurada.

    `install_log` guarda `client_ip` e `user_email` e não tinha política de
    expurgo nenhuma: crescia para sempre com dado pessoal. Zero mantém o
    comportamento anterior (guardar tudo) de propósito — ligar o expurgo é
    decisão de quem responde pelos dados, não default de migration.

    Devolve o que fez, para o cron reportar em vez de trabalhar em silêncio.
    """
    if dias is None:
        try:
            from app.settings_state import load_settings

            dias = int(load_settings().trilha_retencao_dias or 0)
        except Exception as e:  # noqa: BLE001
            logger.exception("Falha ao ler a retenção configurada")
            return {"executado": False, "motivo": f"configuração ilegível: {e}"}

    if not dias or dias <= 0:
        return {"executado": False, "motivo": "retenção desligada (0 = guardar tudo)"}

    client = _banco()
    if not client:
        return {"executado": False, "motivo": "Banco não configurado"}

    corte = (datetime.now(timezone.utc) - timedelta(days=dias)).isoformat()
    try:
        r = (
            client.table("install_log")
            .delete()
            .lt("created_at", corte)
            .execute()
        )
        apagados = len(r.data or [])
        logger.info("Expurgo de install_log: %s registros anteriores a %s", apagados, corte)
        return {"executado": True, "apagados": apagados, "corte": corte, "retencao_dias": dias}
    except Exception as e:  # noqa: BLE001
        logger.exception("Falha no expurgo de install_log")
        return {"executado": False, "motivo": str(e)}


# ──────────────────────────────────────────────────────────────────────────
# CRUD — install_token
# ──────────────────────────────────────────────────────────────────────────

def create_install_token(
    user_id: str,
    user_email: str,
    target_machine: str,
    certificate_ids: List[str],
    client_ip: Optional[str] = None,
) -> Tuple[str, str, datetime]:
    """
    Cria um token de uso único para instalação.
    Retorna (token_raw, token_id, expires_at).
    """
    client = _banco()
    if not client:
        raise RuntimeError("Banco não configurado")

    token_raw = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token_raw.encode()).hexdigest()
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=ttl_do_token())

    row = {
        "token_hash": token_hash,
        "user_id": user_id,
        "user_email": user_email,
        "target_machine": target_machine,
        "certificate_ids": certificate_ids,
        "created_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
        "client_ip": client_ip,
    }

    try:
        r = client.table("install_token").insert(row).execute()
        token_id = str(r.data[0]["id"]) if r.data else ""
        return token_raw, token_id, expires_at
    except Exception:
        logger.exception("Falha ao criar install_token")
        raise


def validate_and_consume_token(token_raw: str) -> Optional[Dict[str, Any]]:
    """
    Valida e consome um token de instalação, de forma atômica.

    Retorna os dados do token se válido; None se inválido, expirado ou já
    consumido.

    A implementação anterior fazia SELECT e depois UPDATE em duas chamadas: dois
    resgates simultâneos passavam pelo SELECT antes de qualquer UPDATE e ambos
    recebiam o bundle — "uso único" era apenas intenção. O blueprint previa
    `SELECT ... FOR UPDATE`, que não existe na API REST do Supabase.

    A solução equivalente é um compare-and-swap: o UPDATE traz as condições
    (`consumed_at IS NULL` e `expires_at > agora`) na própria cláusula WHERE.
    O Postgres serializa UPDATEs concorrentes na mesma linha, então exatamente
    um deles encontra `consumed_at IS NULL` e escreve; o outro casa com zero
    linhas. Quem recebe linha de volta é o dono do token.
    """
    client = _banco()
    if not client:
        return None

    token_hash = hashlib.sha256(token_raw.encode()).hexdigest()
    now = datetime.now(timezone.utc)

    try:
        r = (
            client.table("install_token")
            .update({"consumed_at": now.isoformat()})
            .eq("token_hash", token_hash)
            .is_("consumed_at", "null")
            .gt("expires_at", now.isoformat())
            .execute()
        )
        rows = r.data or []
        if not rows:
            # Não distinguimos os motivos para o chamador: token inexistente,
            # expirado, já consumido e perda da corrida produzem a mesma
            # resposta, para não virar oráculo de tokens válidos.
            logger.info("Resgate de token recusado (inexistente, expirado, consumido ou corrida).")
            return None

        if len(rows) > 1:
            # token_hash é UNIQUE na migration; se isto aparecer, o índice sumiu.
            logger.error("install_token com token_hash duplicado — verifique o índice UNIQUE.")

        return rows[0]
    except Exception:
        logger.exception("Falha ao validar/consumir install_token")
        return None


def prazo_do_token(token_id: str, user_email: str) -> Optional[Dict[str, Any]]:
    """
    Até quando aquele pedido ainda vale — para a tela poder dizer que expirou.

    ── Por que a tela precisa disto ──────────────────────────────────────

    O token vale minutos; o comando espera na fila. Quem clica e sai para
    almoçar volta e encontra `failed`, sem nada explicando. Pior: entre o
    momento em que o prazo acaba e o momento em que a máquina acorda, o pedido
    já está morto e a tela continua dizendo "aguardando" — afirmando andamento
    onde não há mais nenhum.

    ── Escopo, e por que ele não é o mesmo do `/redeem` ──────────────────

    `validate_and_consume_token` recusa sem dizer o motivo de propósito: quem
    apresenta um token ali é o portador, e distinguir "expirado" de "não existe"
    diria a quem tenta se aquele valor já existiu.

    Aqui é o contrário. Quem pergunta é a dona do pedido, autenticada, com o
    `token_id` que ELA recebeu ao clicar — e o filtro por `user_email` garante
    isso. Não devolve o token nem o hash: só prazo e se já foi usado.

    Devolve `None` quando não achou — inclusive quando o id é de outra pessoa,
    que a tela apresenta como "ainda aguardando", igual a um pedido recém-saído.
    """
    client = _banco()
    if not client or not (token_id or "").strip():
        return None

    alvo = (user_email or "").strip().lower()
    if not alvo:
        return None

    try:
        r = (
            client.table("install_token")
            .select("id, expires_at, consumed_at, created_at")
            .eq("id", token_id)
            .eq("user_email", alvo)
            .limit(1)
            .execute()
        )
    except Exception:
        logger.exception("Falha ao consultar o prazo do install_token")
        return None

    linhas = r.data or []
    if not linhas:
        return None

    linha = linhas[0]
    expira = _para_datetime(linha.get("expires_at"))
    return {
        "expires_at": linha.get("expires_at"),
        "consumed_at": linha.get("consumed_at"),
        "expirado": bool(expira and datetime.now(timezone.utc) >= expira),
    }


def _para_datetime(valor: Any) -> Optional[datetime]:
    """ISO do Postgres em datetime ciente de fuso. `None` no que não converte.

    Sem fuso vira UTC: o banco grava em UTC e uma leitura ingênua compararia
    contra o relógio local — o que faria o prazo parecer terminado três horas
    antes, ou três horas depois, dependendo de onde o processo roda.
    """
    if not valor:
        return None
    try:
        quando = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return quando if quando.tzinfo else quando.replace(tzinfo=timezone.utc)


# ──────────────────────────────────────────────────────────────────────────
# CRUD — install_log
# ──────────────────────────────────────────────────────────────────────────

def log_event(
    event: str,
    user_id: str,
    user_email: Optional[str] = None,
    token_id: Optional[str] = None,
    certificate_id: Optional[str] = None,
    fingerprint: Optional[str] = None,
    target_machine: Optional[str] = None,
    status: Optional[str] = None,
    detail: Optional[str] = None,
    client_ip: Optional[str] = None,
) -> None:
    """Grava um evento de auditoria na tabela install_log."""
    client = _banco()
    if not client:
        logger.warning("Banco indisponível; log de instalação não gravado: %s", event)
        return

    row: Dict[str, Any] = {
        "event": event,
        "user_id": user_id,
        # Minúsculo: cadeias_de_instalacao filtra o e-mail no banco com igualdade.
        "user_email": (user_email or "").strip().lower() or None,
    }
    if token_id:
        row["token_id"] = token_id
    if certificate_id:
        row["certificate_id"] = certificate_id
    if fingerprint:
        row["fingerprint"] = fingerprint
    if target_machine:
        row["target_machine"] = target_machine
    if status:
        row["status"] = status
    if detail:
        # Truncar detail para evitar overflow
        row["detail"] = (detail or "")[:2000]
    if client_ip:
        row["client_ip"] = client_ip

    try:
        client.table("install_log").insert(row).execute()
    except Exception:
        logger.exception("Falha ao gravar install_log (event=%s)", event)


def list_install_logs(
    limit: int = 100,
    user_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Lista logs de instalação ordenados por data decrescente."""
    client = _banco()
    if not client:
        return []
    try:
        q = client.table("install_log").select("*")
        if user_id:
            q = q.eq("user_id", user_id)
        q = q.order("created_at", desc=True).limit(limit)
        r = q.execute()
        return list(r.data or [])
    except Exception:
        logger.exception("Falha ao listar install_log")
        return []


# Ordem em que os eventos acontecem numa instalação bem-sucedida. Serve para
# dizer ONDE a cadeia parou, que é a única coisa que a lista plana não dizia.
ORDEM_DOS_EVENTOS = ["SOLICITADO", "REDIMIDO", "CONCLUIDO"]


def cadeias_de_instalacao(
    limite: int = 500,
    desde: Optional[str] = None,
    user_email: Optional[str] = None,
    apenas_com_falha: bool = False,
    info: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Agrupa `install_log` por token: uma linha por tentativa de instalação.

    A lista plana mostrava eventos soltos em ordem cronológica, e o que importa
    é **onde a cadeia quebrou**. Os números de produção explicam por quê:

        SOLICITADO 9  →  REDIMIDO 8  →  CONCLUIDO 2
                                        ERRO      6

    Lidos em fila, são 25 linhas sem forma. Agrupados, são nove tentativas das
    quais seis morreram no mesmo ponto e pela mesma causa — que foi como se
    descobriu que a senha estava ausente no cofre.

    `desde` é ISO-8601; período e usuário vão no banco (todos os eventos de um
    token são da mesma pessoa, então filtrar por e-mail não corta cadeia), e a
    falha em memória (o agrupamento precisa da cadeia inteira para saber se ela
    falhou). Filtrar o e-mail só depois do limite fazia as tentativas da pessoa
    sumirem atrás dos 200 eventos mais recentes do portal (revisão 21/11/2026).

    `info`, se vier, recebe `truncado`: se o limite cortou eventos lidos — conta
    os lidos, não as cadeias que sobraram depois dos filtros.

    O limite é fixado em 1.000 porque é o teto do PostgREST: pedir mais devolve
    mil assim mesmo, **sem avisar que truncou**. Melhor um teto declarado que um
    número que parece completo e não é — foi assim que a curva de vencimento do
    dashboard perdeu 29 certificados em silêncio.
    """
    limite = min(limite, 1000)
    client = _banco()
    if not client:
        return []

    try:
        q = client.table("install_log").select("*")
        if desde:
            q = q.gte("created_at", desde)
        if user_email:
            q = q.eq("user_email", user_email.strip().lower())
        r = q.order("created_at", desc=True).limit(limite).execute()
        eventos = list(r.data or [])
        if info is not None:
            info["truncado"] = len(eventos) >= limite
    except Exception:
        logger.exception("Falha ao listar install_log para agrupar")
        return []

    por_token: Dict[str, Dict[str, Any]] = {}
    for ev in eventos:
        # Evento sem token é raro mas existe (falha antes de o token nascer);
        # cai num balde próprio em vez de sumir da trilha.
        chave = str(ev.get("token_id") or f"sem-token:{ev.get('id')}")
        cadeia = por_token.setdefault(
            chave,
            {
                "token_id": ev.get("token_id"),
                "user_email": ev.get("user_email"),
                "target_machine": ev.get("target_machine"),
                "client_ip": ev.get("client_ip"),
                "eventos": [],
                "certificados": set(),
            },
        )
        cadeia["eventos"].append(
            {
                "event": ev.get("event"),
                "status": ev.get("status"),
                "detail": ev.get("detail"),
                "created_at": ev.get("created_at"),
                "certificate_id": ev.get("certificate_id"),
                # REMOVIDO não tem id do cofre, só a impressão digital.
                "fingerprint": ev.get("fingerprint"),
            }
        )
        if ev.get("certificate_id"):
            cadeia["certificados"].add(str(ev["certificate_id"]))

    saida: List[Dict[str, Any]] = []
    for cadeia in por_token.values():
        cadeia["eventos"].sort(key=lambda e: e["created_at"] or "")
        nomes = {e["event"] for e in cadeia["eventos"]}
        falhou = "ERRO" in nomes or any(e["status"] == "FALHA" for e in cadeia["eventos"])
        concluiu = "CONCLUIDO" in nomes

        aviso = ""
        if "REMOVIDO" in nomes and not (nomes & set(ORDEM_DOS_EVENTOS)) and not falhou:
            # A bandeja tirou da estação um certificado que saiu da carteira:
            # não é tentativa de instalação (07/12/2026).
            desfecho, parou_em = "removido", None
            aviso = next((e["detail"] for e in cadeia["eventos"] if e["detail"]), "")
        elif concluiu and not falhou:
            desfecho, parou_em = "concluido", None
        elif falhou:
            desfecho = "falhou"
            # Onde parou = último marco da ordem canônica que chegou a acontecer.
            alcancados = [e for e in ORDEM_DOS_EVENTOS if e in nomes]
            parou_em = alcancados[-1] if alcancados else None
        else:
            desfecho = "incompleto"
            alcancados = [e for e in ORDEM_DOS_EVENTOS if e in nomes]
            parou_em = alcancados[-1] if alcancados else None
            aviso = {
                "SOLICITADO": "A bandeja da estação não buscou o pedido (desligada, sem rede ou o pedido expirou).",
                "REDIMIDO": "A bandeja buscou o certificado, mas não confirmou a instalação.",
            }.get(parou_em or "", "")

        motivos = [
            e["detail"] for e in cadeia["eventos"]
            if e["detail"] and (e["event"] == "ERRO" or e["status"] == "FALHA")
        ]

        cadeia.update(
            {
                "certificados": len(cadeia["certificados"]),
                "desfecho": desfecho,
                "parou_em": parou_em,
                "aviso": aviso,
                "motivos": sorted(set(motivos)),
                "inicio": cadeia["eventos"][0]["created_at"] if cadeia["eventos"] else None,
                "fim": cadeia["eventos"][-1]["created_at"] if cadeia["eventos"] else None,
            }
        )
        saida.append(cadeia)

    if apenas_com_falha:
        saida = [c for c in saida if c["desfecho"] == "falhou"]

    saida.sort(key=lambda c: c["inicio"] or "", reverse=True)
    return saida


def resumo_das_cadeias(cadeias: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Funil e causas, para a tela mostrar o número antes da tabela.

    `causas` é o campo que resolveu o caso real: as seis falhas de produção
    tinham a MESMA causa, e isso só aparece contando os motivos.
    """
    removidas = sum(1 for c in cadeias if c["desfecho"] == "removido")
    total = len(cadeias) - removidas  # remoção não é tentativa de instalação
    concluidas = sum(1 for c in cadeias if c["desfecho"] == "concluido")
    falhadas = sum(1 for c in cadeias if c["desfecho"] == "falhou")

    causas: Dict[str, int] = {}
    for c in cadeias:
        if c["desfecho"] == "removido":
            continue
        for m in c["motivos"]:
            causas[m] = causas.get(m, 0) + 1

    return {
        "total": total,
        "concluidas": concluidas,
        "falhadas": falhadas,
        "incompletas": total - concluidas - falhadas,
        "removidas": removidas,
        "taxa_conclusao": round(100 * concluidas / total) if total else None,
        "causas": dict(sorted(causas.items(), key=lambda kv: -kv[1])),
    }


# ──────────────────────────────────────────────────────────────────────────
# Montagem do bundle criptografado para o agente
# ──────────────────────────────────────────────────────────────────────────

def build_encrypted_bundle(
    certificate_ids: List[str],
    client_public_key_b64: str,
) -> Dict[str, Any]:
    """
    Busca os PFX, decifra do repouso, e re-cifra para o cliente via ECDH.
    Retorna o payload completo para o agente.
    """
    rows = get_pfx_by_ids(certificate_ids)
    if not rows:
        raise ValueError("Nenhum certificado encontrado para os IDs fornecidos")

    certificates = []
    for row in rows:
        # Decifrar PFX do repouso, com a chave da versão e o envelope em que
        # foi gravado (lote 8: AAD amarra o ciphertext a esta linha).
        pfx_bytes = decifrar_pfx_da_linha(row)

        # Re-cifrar para o cliente via ECDH
        bundle = encrypt_bundle_for_client(pfx_bytes, client_public_key_b64)
        bundle["certificateId"] = str(row["id"])
        bundle["fingerprint"] = str(row.get("fingerprint", ""))
        bundle["friendlyName"] = row.get("friendly_name") or row.get("nome_titular") or ""

        # A senha viaja cifrada para ESTE cliente (mesmo ECDH efêmero do PFX),
        # nunca em claro. O consumidor já esperava este formato desde o
        # endurecimento — ver installer_client._decrypt_payload_ecdh. Fica None
        # quando o registro é anterior à volta da senha ao cofre; nesse caso o
        # agente ainda a resolve pelo nome do arquivo local.
        bundle["pfxPassword"] = None
        senha = decifrar_senha_da_linha(row)
        if senha is not None:
            bundle["pfxPassword"] = encrypt_bundle_for_client(
                senha.encode("utf-8"), client_public_key_b64
            )

        certificates.append(bundle)

        # Nota: não há como zerar `pfx_bytes` de forma confiável aqui. `bytes` é
        # imutável em Python; reatribuir o nome (como se fazia antes) só cria um
        # objeto novo e deixa o PFX em claro na memória até o GC. Registrado como
        # limitação em vez de fingir mitigação.

    return {"certificates": certificates}


# ──────────────────────────────────────────────────────────────────────────
# Enfileirar comando de instalação na agent_command_queue
# ──────────────────────────────────────────────────────────────────────────

# `enqueue_install_command` saiu no lote 2 da auditoria (achado #62). Era o
# caminho antigo, que punha o token de instalação na fila DESTE portal; desde
# 23/08/2026 o /prepare pede ao INVENT, e a função só era chamada por teste.
# Mantê-la mantinha viva a capacidade de injetar token na fila local.


def alvo_do_token(token_raw: str) -> Optional[Dict[str, Any]]:
    """A linha do token ainda válido, SEM consumi-lo.

    Existe para conferir a máquina-alvo antes do compare-and-swap de
    `validate_and_consume_token` (achado #21): recusar depois de consumir
    queimaria o token da máquina certa. Devolve None para inexistente,
    expirado ou já consumido — a mesma resposta única, para não virar oráculo.
    """
    client = _banco()
    if not client:
        return None
    token_hash = hashlib.sha256(token_raw.encode()).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    try:
        r = (
            client.table("install_token")
            .select("id, target_machine, user_id, expires_at, consumed_at")
            .eq("token_hash", token_hash)
            .is_("consumed_at", "null")
            .gt("expires_at", now)
            .limit(1)
            .execute()
        )
    except Exception:
        logger.exception("Falha ao consultar o alvo do install_token")
        return None
    linhas = r.data or []
    return dict(linhas[0]) if linhas else None


def revogar_tokens_pendentes(user_id: str) -> int:
    """Queima os tokens de instalação ainda não resgatados desta conta (#22).

    `/claim` não autentica — o token É a credencial. Sem isto, desativar ou
    excluir alguém não alcançava as chaves privadas que ele já tinha pedido e
    ainda não recebido, até o TTL (configurável até 24 h). Marca `consumed_at`
    em vez de apagar: a trilha continua podendo ligar o `token_id` ao pedido.
    """
    client = _banco()
    if not client:
        return 0
    agora = datetime.now(timezone.utc).isoformat()
    try:
        r = (
            client.table("install_token")
            .update({"consumed_at": agora})
            .eq("user_id", user_id)
            .is_("consumed_at", "null")
            .execute()
        )
        return len(r.data or [])
    except Exception:
        logger.exception("Falha ao revogar tokens de instalação de %s", user_id)
        return 0


def _conferir_par_e_emissor(chave: Any, cert: Any) -> None:
    """O PFX tem de ser um certificado emitido por alguém, com a chave dele.

    Auditoria run-2, item 11: os metadados do cofre vêm do certificado dentro
    do PFX, mas um agente comprometido podia montar um autoassinado com
    "CLIENTE:<CNPJ>" no CN, ou o certificado público verdadeiro do cliente com
    uma chave qualquer, e o cofre arquivava sob o CNPJ do cliente. Isto não é
    validar a cadeia até a raiz ICP-Brasil (o portal não carrega as raízes);
    fecha as duas montagens baratas. Certificados extras no PFX (a cadeia da
    AC) continuam aceitos: os A1 de verdade vêm com eles.
    """
    from cryptography.hazmat.primitives import serialization

    if chave is None:
        raise ValueError("PFX sem chave privada: o cofre só guarda certificado que instala.")
    formato = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if chave.public_key().public_bytes(*formato) != cert.public_key().public_bytes(*formato):
        raise ValueError("A chave privada do PFX não é a do certificado.")
    try:
        cert.verify_directly_issued_by(cert)
    except Exception:  # noqa: BLE001 — não se assina sozinho: é o esperado
        return
    raise ValueError("Certificado autoassinado: o cofre só guarda certificado emitido por uma AC.")


def ler_metadados_do_pfx(pfx_bytes: bytes, password: Optional[str]) -> Dict[str, Any]:
    """O que o PFX diz de si mesmo: fingerprint, titular, documento e datas.

    É a única fonte aceita para esses campos no cofre (achado #4). O agente
    continua mandando os dele no corpo, e eles são ignorados — aceitá-los
    deixava gravar um PFX qualquer sob o CNPJ de um cliente do operador-alvo,
    e `assegurar_carteira` compara exatamente esse campo.

    Levanta `ValueError` com texto para o chamador quando o PFX não abre com a
    senha (ou sem senha): um PFX que o portal não lê é um PFX que ele não pode
    prometer a ninguém.
    """
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import pkcs12

    from app.cert_scanner import extract_cn_rfc4514, parse_nome_cnpj_cpf_from_cn

    tentativas = []
    if password:
        tentativas.append(password.encode("utf-8"))
    tentativas.append(None)
    cert = chave = None
    for senha in tentativas:
        try:
            chave, cert, _more = pkcs12.load_key_and_certificates(pfx_bytes, senha)
            if cert is not None:
                break
        except Exception:  # noqa: BLE001
            cert = None
    if cert is None:
        raise ValueError("PFX ilegível com a senha informada: o cofre não guarda o que não consegue abrir.")
    _conferir_par_e_emissor(chave, cert)

    subject = cert.subject.rfc4514_string() if cert.subject else None
    nome, documento, tipo = parse_nome_cnpj_cpf_from_cn(extract_cn_rfc4514(subject))
    return {
        "fingerprint": cert.fingerprint(hashes.SHA256()).hex(),
        "subject": subject,
        "nome_titular": nome,
        "documento": documento,
        "documento_tipo": tipo,
        "not_before": cert.not_valid_before_utc.isoformat(),
        "not_after": cert.not_valid_after_utc.isoformat(),
    }


# ──────────────────────────────────────────────────────────────────────────
# Limpeza de tokens expirados
# ──────────────────────────────────────────────────────────────────────────

def cleanup_expired_tokens() -> int:
    """Remove tokens expirados há mais de 1 dia. Retorna quantidade removida."""
    client = _banco()
    if not client:
        return 0
    cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    try:
        r = (
            client.table("install_token")
            .delete()
            .lt("expires_at", cutoff)
            .execute()
        )
        count = len(r.data or [])
        if count:
            logger.info("Tokens expirados removidos: %d", count)
        return count
    except Exception:
        logger.exception("Falha ao limpar tokens expirados")
        return 0
