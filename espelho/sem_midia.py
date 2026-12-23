"""Lista dos chats cuja mídia a ponte não deve baixar sozinha ("ruido" e "ignorar").

O worker grava a lista no volume da ponte (store/sem_midia.txt, um JID por linha) e a ponte a consulta
antes de cada download automático (skipAutoDownload, em handlers.go). Sem o arquivo, a ponte baixa tudo.
Só o download automático muda: o texto continua chegando, e uma mídia pedida pela API ainda é baixada.
"""
import os
from pathlib import Path

import psycopg

ARQUIVO = "sem_midia.txt"
CLASSES = ("ruido", "ignorar")


def gravar_sem_midia(pg: psycopg.Connection, store: Path) -> bool:
    """Atualiza a lista se ela mudou; devolve True se gravou."""
    jids = [r[0] for r in pg.execute("SELECT jid FROM chats WHERE classificacao = ANY(%s) ORDER BY jid", (list(CLASSES),))]
    conteudo = "".join(f"{jid}\n" for jid in jids).encode()
    destino = store / ARQUIVO
    if destino.is_file() and destino.read_bytes() == conteudo:
        return False
    # Troca atômica: a ponte nunca lê a lista pela metade.
    temporario = store / f"{ARQUIVO}.tmp"
    temporario.write_bytes(conteudo)
    os.replace(temporario, destino)
    return True
