"""Entrega os segredos do cofre ao whatsapp-mcp (ponte, MCP, espelho e worker).

Mesmo módulo do bomgado-brain, do plataforma-dados e do f360-mcp (infra/segredos/segredos.py):
mudanças nos quatro.
Cofre: o Infisical (https://infisical.bomgado.net, projeto "mcp-servers", ambiente prod), com a
machine identity "segredos-mcp-leitura" (Universal Auth, papel Viewer). Durante a transição o
Azure Key Vault kv-bomgado-mcp (só leitura) continua como reserva: se o Infisical não
responder e as variáveis do Key Vault estiverem definidas, a rodada lê de lá. É o único contêiner com
a credencial do cofre. Cada consumidor tem o próprio volume em memória
(tmpfs), montado aqui em /run/segredos/<grupo>, e recebe nele só o que usa, num arquivo
segredos.env que o com_segredos.sh carrega antes de iniciar o processo.

Grupos: uma variável SEGREDOS_<GRUPO> por consumidor, com os nomes das variáveis de ambiente
separados por espaço. No cofre, o nome é a variável em minúsculas com hífen
(POSTGRES_PASSWORD -> postgres-password). Sufixo "?" = opcional (se não existir, fica de fora).
Sufixo "@" = entregue como arquivo próprio (/run/segredos/<VARIAVEL>), fora do segredos.env: para
valores com quebra de linha, como a chave privada do GitHub App do git-sync. "@?" = arquivo opcional.

No Infisical o nome é a própria variável (POSTGRES_PASSWORD); no Key Vault, em minúsculas com hífen.

Relê o cofre a cada ATUALIZAR_A_CADA segundos (padrão 1 h): uma senha trocada no cofre chega ao
serviço no próximo reinício dele. Falha na releitura só registra e mantém os arquivos atuais.

Pastas do Infisical: INFISICAL_PASTAS, separadas por espaço (padrão só a raiz). Nome repetido entre
pastas é erro.
"""
import json
import logging
import os
import signal
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

PREFIXO = "SEGREDOS_"
PASTA = Path("/run/segredos")
PRONTO = Path("/tmp/pronto")  # healthcheck: primeira entrega completa

log = logging.getLogger("segredos")


def nome_no_cofre(variavel: str) -> str:
    return variavel.lower().replace("_", "-")


def grupos(env: dict[str, str]) -> dict[str, list[str]]:
    return {k[len(PREFIXO):].lower(): v.split() for k, v in env.items() if k.startswith(PREFIXO)}


def linha_env(nome: str, valor: str) -> str:
    """NOME='valor' com aspas simples escapadas, seguro para `. arquivo` no sh."""
    if "\n" in valor:
        raise ValueError(f"{nome}: valor com quebra de linha não é suportado")
    return f"{nome}='" + valor.replace("'", "'\\''") + "'\n"


def entregar(ler_segredo, env: dict[str, str], pasta: Path = PASTA) -> None:
    """ler_segredo(nome_no_cofre) -> valor, ou None se não existir no cofre."""
    lidos: dict[str, str | None] = {}
    entregas: dict[str, dict[str, str]] = {}  # grupo -> {nome do arquivo: conteúdo}
    for grupo, variaveis in grupos(env).items():
        valores, soltos = {}, {}
        for item in variaveis:
            opcional = item.endswith("?")
            variavel = item.rstrip("?")
            como_arquivo = variavel.endswith("@")
            variavel = variavel.rstrip("@")
            nome = nome_no_cofre(variavel)
            if nome not in lidos:
                lidos[nome] = ler_segredo(nome)
            if lidos[nome] is not None:
                (soltos if como_arquivo else valores)[variavel] = lidos[nome]
            elif not opcional:
                raise LookupError(f"segredo '{nome}' (grupo {grupo}) não existe no cofre")
        entregas[grupo] = {"segredos.env": "".join(linha_env(k, v) for k, v in valores.items()), **soltos}
    # Só grava depois de ler tudo: ou todos os grupos são atualizados, ou nenhum.
    for grupo, arquivos in entregas.items():
        destino = pasta / grupo
        destino.mkdir(parents=True, exist_ok=True)
        # O segredos.env por último: o com_segredos.sh espera por ele, então os soltos já existem.
        for nome_arquivo in sorted(arquivos, key=lambda n: n == "segredos.env"):
            temp = destino / f".{nome_arquivo}.tmp"
            temp.write_text(arquivos[nome_arquivo], encoding="utf-8")
            temp.chmod(0o644)  # volume exclusivo do consumidor; o usuário dele nem sempre é root
            temp.replace(destino / nome_arquivo)
        log.info("grupo %s: %d segredo(s) no env, %d em arquivo", grupo,
                 arquivos["segredos.env"].count("\n"), len(arquivos) - 1)


def _leitor_do_cofre():
    from azure.core.exceptions import ResourceNotFoundError
    from azure.identity import ClientSecretCredential
    from azure.keyvault.secrets import SecretClient

    cliente = SecretClient(
        vault_url=os.environ["KEYVAULT_URL"],
        credential=ClientSecretCredential(
            os.environ["AZURE_TENANT_ID"], os.environ["AZURE_CLIENT_ID"], os.environ["AZURE_CLIENT_SECRET"]
        ),
    )

    def ler(nome: str) -> str | None:
        try:
            return cliente.get_secret(nome).value
        except ResourceNotFoundError:
            return None

    return ler


def _leitor_do_infisical():
    """Devolve uma função que, a cada chamada, faz login e lê o ambiente inteiro (uma requisição)."""
    url = os.environ["INFISICAL_URL"].rstrip("/")
    projeto = os.environ["INFISICAL_PROJETO"]
    ambiente = os.getenv("INFISICAL_AMBIENTE", "prod")

    def requisicao(caminho: str, corpo: dict | None = None, token: str | None = None) -> dict:
        # User-Agent próprio: o Cloudflare bloqueia o "Python-urllib" padrão (erro 1010, 403).
        cabecalhos = {"Accept": "application/json", "User-Agent": "bomgado-segredos/1.0"}
        dados = None
        if corpo is not None:
            dados = json.dumps(corpo).encode()
            cabecalhos["Content-Type"] = "application/json"
        if token:
            cabecalhos["Authorization"] = f"Bearer {token}"
        pedido = urllib.request.Request(url + caminho, data=dados, headers=cabecalhos)
        with urllib.request.urlopen(pedido, timeout=30) as resposta:
            return json.load(resposta)

    # Pastas lidas do ambiente (INFISICAL_PASTAS, separadas por espaço; padrão só a raiz). Ex.: "/ /Logus".
    # O nome do segredo precisa ser único entre as pastas: repetido é erro, para não trocar um valor por outro.
    pastas = os.getenv("INFISICAL_PASTAS", "/").split() or ["/"]

    def rodada():
        token = requisicao("/api/v1/auth/universal-auth/login", {
            "clientId": os.environ["INFISICAL_CLIENT_ID"],
            "clientSecret": os.environ["INFISICAL_CLIENT_SECRET"],
        })["accessToken"]
        segredos: dict[str, str] = {}
        for pasta in pastas:
            consulta = urllib.parse.urlencode({
                "projectId": projeto, "environment": ambiente, "secretPath": pasta,
                "viewSecretValue": "true", "expandSecretReferences": "false", "includeImports": "false",
            })
            for s in requisicao(f"/api/v4/secrets?{consulta}", token=token)["secrets"]:
                if s["secretKey"] in segredos:
                    raise LookupError(f"Infisical: segredo {s['secretKey']} repetido em mais de uma pasta ({pasta})")
                segredos[s["secretKey"]] = s["secretValue"]
        if not segredos:
            raise LookupError(f"Infisical: nenhum segredo em {ambiente} (projeto {projeto})")
        return lambda nome: segredos.get(nome.replace("-", "_").upper())

    return rodada


def fonte():
    """Devolve uma função que, a cada rodada, entrega o leitor da vez: Infisical, ou o Key Vault de reserva."""
    infisical = _leitor_do_infisical() if os.getenv("INFISICAL_CLIENT_ID") else None
    cofre = _leitor_do_cofre() if os.getenv("KEYVAULT_URL") else None
    if not (infisical or cofre):
        raise SystemExit("defina INFISICAL_* ou KEYVAULT_URL/AZURE_*")

    def leitor():
        if infisical:
            try:
                return infisical()
            except Exception as erro:  # noqa: BLE001 - cai para o Key Vault, se houver
                if not cofre:
                    raise
                log.warning("Infisical indisponível (%s); lendo do Key Vault", erro)
        return cofre

    return leitor


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("azure").setLevel(logging.WARNING)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # PID 1 não termina com SIGTERM sem handler
    if not grupos(dict(os.environ)):
        raise SystemExit("nenhum grupo SEGREDOS_<GRUPO> definido")
    leitor = fonte()
    entregar(leitor(), dict(os.environ))  # falha aqui = contêiner cai e o Docker tenta de novo
    PRONTO.touch()
    intervalo = int(os.getenv("ATUALIZAR_A_CADA", "3600"))
    while True:
        time.sleep(intervalo)
        try:
            entregar(leitor(), dict(os.environ))
        except Exception as erro:  # noqa: BLE001 - mantém os arquivos atuais
            log.error("releitura do cofre falhou, mantendo os segredos atuais: %s", erro)


if __name__ == "__main__":
    main()
