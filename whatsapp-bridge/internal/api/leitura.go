package api

// Leitura restrita de grupos para rotinas automáticas (fork-local, 24/12/2026).
//
// A chave geral da ponte (API_KEY) lê e manda mensagem em qualquer conversa do número. Para o Airflow
// ler o grupo dos Caixas (conciliação do F360) existe uma chave só de leitura, nestas rotas:
//   - API_KEY_LEITURA: a chave (sem ela, as rotas ficam desligadas e respondem 404);
//   - CHATS_LEITURA: JIDs que podem ser lidos, separados por vírgula.
// GET /api/leitura?chat_jid=...&desde=RFC3339[&limite=N] devolve as mensagens do chat desde o horário;
// GET /api/leitura/midia?chat_jid=...&id=... devolve a foto ou o documento de uma mensagem (só o que a
// ponte já tem no disco). A chave não manda mensagens, não baixa nada novo e não vê outras conversas.

import (
	"crypto/subtle"
	"database/sql"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"whatsapp-bridge/internal/config"
	"whatsapp-bridge/internal/security"
)

const (
	limitePadraoLeitura = 500
	limiteMaxLeitura    = 2000
	maxMidiaLeitura     = 20 << 20
)

var tiposMidiaLeitura = map[string]string{"image": "image/jpeg", "document": "application/octet-stream"}

var inseguroAuto = regexp.MustCompile(`[^a-zA-Z0-9._-]`)

type mensagemLida struct {
	ID        string    `json:"id"`
	Momento   time.Time `json:"momento"`
	Remetente string    `json:"remetente"`
	Nome      string    `json:"nome,omitempty"`
	Texto     string    `json:"texto,omitempty"`
	DeMim     bool      `json:"de_mim,omitempty"`
	TipoMidia string    `json:"tipo_midia,omitempty"`
	Arquivo   string    `json:"arquivo,omitempty"`
	RespostaA string    `json:"resposta_a,omitempty"`
}

func chatsLeitura() map[string]bool {
	d := map[string]bool{}
	for _, j := range strings.Split(os.Getenv("CHATS_LEITURA"), ",") {
		if j = strings.TrimSpace(j); j != "" {
			d[j] = true
		}
	}
	return d
}

// validarLeitura confere a chave, o método e o chat. Devolve o chat, ou o código HTTP e o motivo.
func validarLeitura(r *http.Request) (string, int, string) {
	chave := os.Getenv("API_KEY_LEITURA")
	if chave == "" {
		return "", http.StatusNotFound, "Not found"
	}
	if r.Method != http.MethodGet {
		return "", http.StatusMethodNotAllowed, "Method not allowed"
	}
	if subtle.ConstantTimeCompare([]byte(r.Header.Get("X-API-Key")), []byte(chave)) != 1 {
		return "", http.StatusUnauthorized, "Unauthorized"
	}
	chat := r.URL.Query().Get("chat_jid")
	if !chatsLeitura()[chat] {
		return "", http.StatusForbidden, "Chat not allowed"
	}
	return chat, 0, ""
}

func recusarLeitura(w http.ResponseWriter, r *http.Request, status int, motivo string) {
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		ip := r.RemoteAddr
		if f := r.Header.Get("X-Forwarded-For"); f != "" {
			ip = strings.Split(f, ",")[0]
		}
		security.LogAuthFailure(ip, r.Header.Get("User-Agent"), "leitura: "+motivo)
	}
	SendJSONError(w, motivo, status)
}

// handleLeitura: GET /api/leitura?chat_jid=...&desde=RFC3339[&limite=N], da mais antiga para a mais nova.
func (s *Server) handleLeitura(w http.ResponseWriter, r *http.Request) {
	chat, status, motivo := validarLeitura(r)
	if status != 0 {
		recusarLeitura(w, r, status, motivo)
		return
	}
	desde, err := time.Parse(time.RFC3339, r.URL.Query().Get("desde"))
	if err != nil {
		SendJSONError(w, "desde must be RFC3339", http.StatusBadRequest)
		return
	}
	limite := limitePadraoLeitura
	if v := r.URL.Query().Get("limite"); v != "" {
		if n, err := strconv.Atoi(v); err == nil && n > 0 {
			limite = min(n, limiteMaxLeitura)
		}
	}
	msgs, err := lerMensagens(s.messageStore.GetDB(), chat, desde, limite)
	if err != nil {
		SendJSONError(w, "Failed to read messages", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"success": true, "count": len(msgs), "messages": msgs})
}

// lerMensagens: as mensagens do chat desde o horário, da mais antiga para a mais nova (no máximo
// limite). O SQLite guarda o horário como texto com o fuso de quem gravou, então o corte por data é
// feito aqui, sobre as limiteMaxLeitura mais recentes, e não por comparação de texto no SQL.
func lerMensagens(db *sql.DB, chat string, desde time.Time, limite int) ([]mensagemLida, error) {
	rows, err := db.Query(
		`SELECT id, sender, COALESCE(sender_name, ''), COALESCE(content, ''), timestamp, is_from_me,
		        COALESCE(media_type, ''), COALESCE(filename, ''), COALESCE(quoted_message_id, '')
		 FROM messages WHERE chat_jid = ? ORDER BY timestamp DESC LIMIT ?`,
		chat, limiteMaxLeitura,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var recentes []mensagemLida
	for rows.Next() {
		var m mensagemLida
		if err := rows.Scan(&m.ID, &m.Remetente, &m.Nome, &m.Texto, &m.Momento, &m.DeMim,
			&m.TipoMidia, &m.Arquivo, &m.RespostaA); err != nil {
			return nil, err
		}
		if m.Momento.Before(desde) {
			continue
		}
		recentes = append(recentes, m)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	sort.Slice(recentes, func(i, j int) bool { return recentes[i].Momento.Before(recentes[j].Momento) })
	if len(recentes) > limite {
		recentes = recentes[:limite]
	}
	if recentes == nil {
		recentes = []mensagemLida{}
	}
	return recentes, nil
}

// caminhosMidia: onde a ponte pode ter gravado a mídia, na ordem de procura: o download automático
// (store/<jid>/<arquivo>) e o da API (store/media/<jid>/<id><ext>).
func caminhosMidia(store, chat, id, tipo, arquivo string) []string {
	nome := arquivo
	if nome == "" {
		nome = id + ".bin"
	}
	c := []string{filepath.Join(store, inseguroAuto.ReplaceAllString(chat, "_"), inseguroAuto.ReplaceAllString(nome, "_"))}
	ext := mediaExt[tipo]
	if tipo == "document" && filepath.Ext(arquivo) != "" {
		ext = filepath.Ext(arquivo)
	}
	return append(c, filepath.Join(store, "media", sanitizePath(chat), sanitizePath(id)+ext))
}

// handleLeituraMidia: GET /api/leitura/midia?chat_jid=...&id=..., só imagens e documentos já no disco.
func (s *Server) handleLeituraMidia(w http.ResponseWriter, r *http.Request) {
	chat, status, motivo := validarLeitura(r)
	if status != 0 {
		recusarLeitura(w, r, status, motivo)
		return
	}
	id := r.URL.Query().Get("id")
	var tipo, arquivo string
	err := s.messageStore.GetDB().QueryRow(
		`SELECT COALESCE(media_type, ''), COALESCE(filename, '') FROM messages WHERE id = ? AND chat_jid = ?`,
		id, chat,
	).Scan(&tipo, &arquivo)
	if err != nil {
		SendJSONError(w, "message not found", http.StatusNotFound)
		return
	}
	mime, ok := tiposMidiaLeitura[tipo]
	if !ok {
		SendJSONError(w, "no image or document in this message", http.StatusBadRequest)
		return
	}
	for _, p := range caminhosMidia(config.StoreDir(), chat, id, tipo, arquivo) {
		info, err := os.Stat(p)
		if err != nil || info.Size() == 0 {
			continue
		}
		if info.Size() > maxMidiaLeitura {
			SendJSONError(w, "media exceeds size limit", http.StatusRequestEntityTooLarge)
			return
		}
		dados, err := os.ReadFile(p)
		if err != nil {
			break
		}
		if tipo == "document" {
			mime = http.DetectContentType(dados)
		}
		w.Header().Set("Content-Type", mime)
		w.Header().Set("Content-Length", strconv.Itoa(len(dados)))
		_, _ = w.Write(dados)
		return
	}
	SendJSONError(w, "media not on disk", http.StatusNotFound)
}
