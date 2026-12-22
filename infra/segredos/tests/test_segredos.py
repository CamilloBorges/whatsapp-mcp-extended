import json
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import segredos as segredos_mod  # noqa: E402
from segredos import entregar, grupos, linha_env, nome_no_cofre  # noqa: E402

COFRE = {"postgres-password": "p0", "mcp-db-password": "m'1 $x", "entra-tenant-id": "t",
         "gitsync-chave": "-----BEGIN-----\nabc\n-----END-----\n"}


def leitor(chamadas):
    def ler(nome):
        chamadas.append(nome)
        return COFRE.get(nome)
    return ler


def test_nome_no_cofre():
    assert nome_no_cofre("POSTGRES_PASSWORD") == "postgres-password"


def test_grupos_ignora_outras_variaveis():
    env = {"SEGREDOS_MCP": "MCP_DB_PASSWORD", "SEGREDOS_API": " A  B? ", "PATH": "x"}
    assert grupos(env) == {"mcp": ["MCP_DB_PASSWORD"], "api": ["A", "B?"]}


def test_entrega_por_grupo_lendo_cada_segredo_uma_vez(tmp_path):
    chamadas = []
    env = {
        "SEGREDOS_POSTGRES": "POSTGRES_PASSWORD MCP_DB_PASSWORD",
        "SEGREDOS_MCP": "MCP_DB_PASSWORD ENTRA_GROUP_ID?",
    }
    entregar(leitor(chamadas), env, tmp_path)
    assert (tmp_path / "postgres" / "segredos.env").read_text().count("\n") == 2
    mcp = (tmp_path / "mcp" / "segredos.env").read_text()
    assert mcp.startswith("MCP_DB_PASSWORD=") and "ENTRA_GROUP_ID" not in mcp
    assert chamadas.count("mcp-db-password") == 1


def test_obrigatorio_ausente_nao_grava_nada(tmp_path):
    env = {"SEGREDOS_A": "POSTGRES_PASSWORD", "SEGREDOS_B": "NAO_EXISTE"}
    with pytest.raises(LookupError, match="nao-existe"):
        entregar(leitor([]), env, tmp_path)
    assert not list(tmp_path.iterdir())


def test_segredo_como_arquivo_fica_fora_do_env(tmp_path):
    env = {"SEGREDOS_GIT": "POSTGRES_PASSWORD GITSYNC_CHAVE@ OUTRA_CHAVE@?"}
    entregar(leitor([]), env, tmp_path)
    assert (tmp_path / "git" / "GITSYNC_CHAVE").read_text() == COFRE["gitsync-chave"]
    assert not (tmp_path / "git" / "OUTRA_CHAVE").exists()
    assert (tmp_path / "git" / "segredos.env").read_text() == "POSTGRES_PASSWORD='p0'\n"


def test_segredo_como_arquivo_obrigatorio_ausente(tmp_path):
    with pytest.raises(LookupError, match="nao-existe"):
        entregar(leitor([]), {"SEGREDOS_GIT": "NAO_EXISTE@"}, tmp_path)


def test_quebra_de_linha_rejeitada():
    with pytest.raises(ValueError):
        linha_env("X", "a\nb")


@pytest.mark.skipif(not shutil.which("sh"), reason="sem sh")
def test_arquivo_carregado_pelo_sh_preserva_o_valor(tmp_path):
    arquivo = tmp_path / "s.env"
    valor = "a'b\"c $HOME `x` \\ ;d"
    arquivo.write_text(linha_env("X", valor))
    saida = subprocess.run(
        ["sh", "-c", f'set -a; . "{arquivo.as_posix()}"; printf %s "$X"'],
        capture_output=True, text=True, check=True,
    ).stdout
    assert saida == valor


class _Resposta:
    def __init__(self, corpo):
        self.corpo = json.dumps(corpo).encode()

    def read(self, *_):
        return self.corpo

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _infisical_falso(monkeypatch, segredos, pedidos, por_pasta=None):
    """segredos: os da raiz; por_pasta: {"/Pasta": {...}} para as demais pastas."""
    def urlopen(pedido, timeout):
        pedidos.append(pedido)
        if pedido.full_url.endswith("/universal-auth/login"):
            return _Resposta({"accessToken": "tok", "expiresIn": 60})
        pasta = urllib.parse.parse_qs(urllib.parse.urlsplit(pedido.full_url).query)["secretPath"][0]
        dados = segredos if pasta == "/" else (por_pasta or {}).get(pasta, {})
        return _Resposta({"secrets": [{"secretKey": k, "secretValue": v} for k, v in dados.items()]})
    monkeypatch.setattr(segredos_mod.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("INFISICAL_URL", "https://cofre.exemplo/")
    monkeypatch.setenv("INFISICAL_PROJETO", "proj")
    monkeypatch.setenv("INFISICAL_CLIENT_ID", "id")
    monkeypatch.setenv("INFISICAL_CLIENT_SECRET", "segredo")
    monkeypatch.delenv("KEYVAULT_URL", raising=False)
    monkeypatch.delenv("INFISICAL_PASTAS", raising=False)


def test_infisical_le_o_ambiente_numa_requisicao_e_mapeia_o_nome(monkeypatch, tmp_path):
    pedidos = []
    _infisical_falso(monkeypatch, {"POSTGRES_PASSWORD": "p0", "VALOR_COM_REFERENCIA": "a${b}"}, pedidos)
    ler = segredos_mod.fonte()()
    assert ler("postgres-password") == "p0"
    assert ler("valor-com-referencia") == "a${b}"
    assert ler("nao-existe") is None
    assert len(pedidos) == 2
    consulta = pedidos[1].full_url
    assert consulta.startswith("https://cofre.exemplo/api/v4/secrets?")
    assert "projectId=proj" in consulta and "environment=prod" in consulta
    assert "expandSecretReferences=false" in consulta
    assert pedidos[1].get_header("Authorization") == "Bearer tok"
    assert all(p.get_header("User-agent") == "bomgado-segredos/1.0" for p in pedidos)
    entregar(ler, {"SEGREDOS_PG": "POSTGRES_PASSWORD"}, tmp_path)
    assert (tmp_path / "pg" / "segredos.env").read_text() == "POSTGRES_PASSWORD='p0'\n"


def test_infisical_le_as_pastas_configuradas(monkeypatch):
    pedidos = []
    _infisical_falso(monkeypatch, {"A": "1"}, pedidos, {"/Logus": {"LOGUS_SMB_SENHA": "s"}})
    monkeypatch.setenv("INFISICAL_PASTAS", "/ /Logus")
    ler = segredos_mod.fonte()()
    assert ler("a") == "1" and ler("logus-smb-senha") == "s"
    assert len(pedidos) == 3  # login + uma leitura por pasta


def test_infisical_nome_repetido_entre_pastas_e_erro(monkeypatch):
    _infisical_falso(monkeypatch, {"A": "1"}, [], {"/Logus": {"A": "2"}})
    monkeypatch.setenv("INFISICAL_PASTAS", "/ /Logus")
    with pytest.raises(LookupError):
        segredos_mod.fonte()()


def test_infisical_vazio_e_erro(monkeypatch):
    _infisical_falso(monkeypatch, {}, [])
    with pytest.raises(LookupError):
        segredos_mod.fonte()()


def test_infisical_fora_do_ar_cai_para_o_key_vault(monkeypatch):
    _infisical_falso(monkeypatch, {}, [])

    def fora(*_a, **_k):
        raise OSError("sem rede")
    monkeypatch.setattr(segredos_mod.urllib.request, "urlopen", fora)
    monkeypatch.setenv("KEYVAULT_URL", "https://kv.exemplo")
    reserva = lambda nome: "do-cofre"  # noqa: E731
    monkeypatch.setattr(segredos_mod, "_leitor_do_cofre", lambda: reserva)
    assert segredos_mod.fonte()() is reserva


def test_infisical_fora_do_ar_sem_reserva_falha(monkeypatch):
    _infisical_falso(monkeypatch, {}, [])
    monkeypatch.setattr(segredos_mod.urllib.request, "urlopen", lambda *_a, **_k: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        segredos_mod.fonte()()


def test_sem_nenhum_cofre(monkeypatch):
    for v in ("INFISICAL_CLIENT_ID", "KEYVAULT_URL"):
        monkeypatch.delenv(v, raising=False)
    with pytest.raises(SystemExit):
        segredos_mod.fonte()
