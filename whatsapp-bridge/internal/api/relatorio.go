package api

// Envio restrito de relatórios automáticos (fork-local, 21/12/2026).
//
// A chave geral da ponte (API_KEY) permite mandar mensagem para qualquer conversa do número. Para os
// relatórios do Airflow (ex.: inadimplentes do dia) existe uma segunda chave, só para esta rota:
//   - API_KEY_RELATORIOS: a chave (sem ela, a rota fica desligada e responde 404);
//   - DESTINOS_RELATORIOS: JIDs aceitos, separados por vírgula (ex.: o próprio chat e um grupo).
// A rota só manda texto (sem mídia, sem menções) e só para um JID da lista. Mesmo vazada, a chave não
// lê mensagens nem fala com outras conversas.

import (
	"crypto/subtle"
	"encoding/json"
	"net/http"
	"os"
	"strings"
	"unicode/utf8"

	"whatsapp-bridge/internal/security"
	"whatsapp-bridge/internal/types"
)

const maxTextoRelatorio = 6000

type pedidoRelatorio struct {
	Recipient string `json:"recipient"`
	Message   string `json:"message"`
}

func destinosRelatorios() map[string]bool {
	d := map[string]bool{}
	for _, j := range strings.Split(os.Getenv("DESTINOS_RELATORIOS"), ",") {
		if j = strings.TrimSpace(j); j != "" {
			d[j] = true
		}
	}
	return d
}

// validarRelatorio confere chave, destino e texto. Devolve o pedido, ou o código HTTP e o motivo.
func validarRelatorio(r *http.Request) (pedidoRelatorio, int, string) {
	var p pedidoRelatorio
	chave := os.Getenv("API_KEY_RELATORIOS")
	if chave == "" {
		return p, http.StatusNotFound, "Not found"
	}
	if r.Method != http.MethodPost {
		return p, http.StatusMethodNotAllowed, "Method not allowed"
	}
	if subtle.ConstantTimeCompare([]byte(r.Header.Get("X-API-Key")), []byte(chave)) != 1 {
		return p, http.StatusUnauthorized, "Unauthorized"
	}
	if err := json.NewDecoder(http.MaxBytesReader(nil, r.Body, 64*1024)).Decode(&p); err != nil {
		return p, http.StatusBadRequest, "Invalid request format"
	}
	if !destinosRelatorios()[p.Recipient] {
		return p, http.StatusForbidden, "Recipient not allowed"
	}
	if strings.TrimSpace(p.Message) == "" || utf8.RuneCountInString(p.Message) > maxTextoRelatorio {
		return p, http.StatusBadRequest, "Message empty or too long"
	}
	return p, 0, ""
}

// handleRelatorio: POST /api/relatorio {recipient, message}, com X-API-Key = API_KEY_RELATORIOS.
func (s *Server) handleRelatorio(w http.ResponseWriter, r *http.Request) {
	p, status, motivo := validarRelatorio(r)
	if status != 0 {
		if status == http.StatusUnauthorized || status == http.StatusForbidden {
			ip := r.RemoteAddr
			if f := r.Header.Get("X-Forwarded-For"); f != "" {
				ip = strings.Split(f, ",")[0]
			}
			security.LogAuthFailure(ip, r.Header.Get("User-Agent"), "relatorio: "+motivo)
		}
		SendJSONError(w, motivo, status)
		return
	}
	result := s.client.SendMessage(s.messageStore, p.Recipient, p.Message, "")
	w.Header().Set("Content-Type", "application/json")
	if !result.Success {
		w.WriteHeader(http.StatusInternalServerError)
	}
	_ = json.NewEncoder(w).Encode(types.SendMessageResponse{
		Success:   result.Success,
		Message:   result.Error,
		MessageID: result.MessageID,
		Timestamp: result.Timestamp,
		Recipient: p.Recipient,
	})
}
