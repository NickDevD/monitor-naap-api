// Partes comuns das sugestões: rótulos, conteúdo detalhado, anexos e conversa (autor e Gestão).
import { useState } from "react";
import { Bug, FileSpreadsheet, FileText, MessageSquare, Send, Sparkles, Trash2, TrendingUp } from "lucide-react";
import { Badge, Button, Dialog, Empty, IconButton, LoadingCard, displayName, formatDateTime, initials, timeAgo } from "./ui.jsx";

export const KINDS = {
  nova_ferramenta: { label: "Nova ferramenta", hint: "Algo que o sistema ainda não faz.", icon: Sparkles },
  melhoria: { label: "Melhoria", hint: "Deixar melhor uma tela ou função que já existe.", icon: TrendingUp },
  problema: { label: "Algo não funciona", hint: "Erro, resultado estranho ou tela travada.", icon: Bug },
  outro: { label: "Outra ideia", hint: "Qualquer outra coisa que ajude o trabalho.", icon: MessageSquare },
};

export const AREAS = [
  "Minha carteira", "Licitações", "Pontos de atenção", "Análise de balanços", "Avisos", "Solicitações",
  "Rotinas e POPs", "Ferramentas e calculadoras", "Equipe e relatórios", "Alertas e notificações", "Algo novo, fora do sistema hoje", "Outra",
];

// Ordem do fluxo. "recusada" encerra fora da linha principal.
export const STATUS = {
  nova: { label: "Recebida", tone: "neutral" },
  em_analise: { label: "Em análise", tone: "info" },
  planejada: { label: "Planejada", tone: "contador" },
  em_desenvolvimento: { label: "Em desenvolvimento", tone: "warning" },
  entregue: { label: "Entregue", tone: "success" },
  recusada: { label: "Não será feita", tone: "neutral" },
};
export const FLOW = ["nova", "em_analise", "planejada", "em_desenvolvimento", "entregue"];

export const FREQUENCY = { diaria: "Todo dia", semanal: "Toda semana", mensal: "Todo mês", eventual: "De vez em quando" };
export const REACH = { so_eu: "Só eu", meu_grupo: "Meu grupo", todos: "Todos os contadores" };
export const IMPACT = {
  baixo: { label: "Ajudaria", hint: "Deixaria mais prático, mas dá para seguir sem." },
  medio: { label: "Economiza tempo", hint: "Tira trabalho manual, repetitivo ou planilha paralela." },
  alto: { label: "Evita erro ou risco", hint: "Evita retrabalho, perda de prazo, multa ou apontamento." },
};
export const PRIORITY = {
  urgente: { label: "Urgente", tone: "danger" },
  alta: { label: "Alta", tone: "warning" },
  media: { label: "Média", tone: "info" },
  baixa: { label: "Baixa", tone: "neutral" },
};
export const COMPLEXITY = { pequena: "Pequena", media: "Média", grande: "Grande" };

export const ACCEPT = ".png,.jpg,.jpeg,.webp,.pdf,.xlsx,.docx,.csv";
export const MAX_FILE = 5 * 1024 * 1024;

export function fileSize(bytes) {
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1).replace(".", ",")} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

export function StatusBadge({ status }) {
  const item = STATUS[status] ?? STATUS.nova;
  return <Badge tone={item.tone}>{item.label}</Badge>;
}

export function KindLabel({ kind }) {
  const item = KINDS[kind] ?? KINDS.outro;
  const Icon = item.icon;
  return <span className={`sg-kind ${kind}`}><Icon size={14} aria-hidden="true" />{item.label}</span>;
}

// Linha do andamento: Recebida → … → Entregue (ou "Não será feita").
export function StatusTrack({ status }) {
  const declined = status === "recusada";
  const current = FLOW.indexOf(status);
  return (
    <ol className="sg-track" aria-label="Andamento da sugestão">
      {FLOW.map((key, index) => {
        const state = declined ? "off" : index < current ? "done" : index === current ? "now" : "off";
        return <li key={key} data-state={state} aria-current={state === "now" ? "step" : undefined}><i aria-hidden="true" /><span>{STATUS[key].label}</span></li>;
      })}
      {declined && <li data-state="declined" aria-current="step"><i aria-hidden="true" /><span>{STATUS.recusada.label}</span></li>}
    </ol>
  );
}

const SECTIONS = [
  ["problem", "Problema ou necessidade"],
  ["current_process", "Como é feito hoje"],
  ["expected", "O que deveria acontecer"],
  ["examples", "Exemplos"],
  ["rules", "Regras, normas ou cálculos"],
];

// Moldura do chamado aberto: janela grande e centralizada, conteúdo à esquerda e painel de dados à direita.
// Cada coluna rola sozinha no computador; em telas estreitas vira uma coluna só, com o painel primeiro.
export function SuggestionDialog({ item, error, onClose, side, children }) {
  return (
    <Dialog
      full
      onClose={onClose}
      title={item ? (
        <>
          <span className="sg-issue-key"><span className="sg-number">#{item.number}</span><KindLabel kind={item.kind} /></span>
          {item.title}
        </>
      ) : "Sugestão"}
    >
      {!item ? (error ? <Empty title="Não foi possível abrir">{error.message}</Empty> : <LoadingCard lines={6} />) : (
        <div className="sg-issue">
          <div className="sg-issue-main">{children}</div>
          <aside className="sg-issue-side" aria-label="Dados da sugestão">{side}</aside>
        </div>
      )}
    </Dialog>
  );
}

function When({ value }) {
  return <time dateTime={value} title={formatDateTime(value)}>{timeAgo(value)}</time>;
}

export function SuggestionFacts({ item, showAuthor }) {
  return (
    <section className="sg-panel">
      <h3>Detalhes</h3>
      <dl className="sg-facts">
        {showAuthor && (
          <div>
            <dt>Autor</dt>
            <dd className="sg-author">
              <span className="avatar sm plum" aria-hidden="true">{initials(item.author)}</span>
              <span>{displayName(item.author)}<small>{item.role === "lider" ? "Líder" : "Contador"} · {item.group}</small></span>
            </dd>
          </div>
        )}
        <div><dt>Área</dt><dd>{item.area}</dd></div>
        <div><dt>Frequência</dt><dd>{FREQUENCY[item.frequency]}</dd></div>
        <div><dt>Quem usa</dt><dd>{REACH[item.reach]}</dd></div>
        <div><dt>Impacto</dt><dd>{IMPACT[item.impact]?.label}</dd></div>
        <div><dt>Enviada</dt><dd><When value={item.created_at} /></dd></div>
        <div><dt>Atualizada</dt><dd><When value={item.updated_at} /></dd></div>
      </dl>
    </section>
  );
}

export function SuggestionContent({ item }) {
  return (
    <div className="sg-content">
      {SECTIONS.filter(([key]) => item[key]).map(([key, label]) => (
        <section key={key} className="sg-section">
          <h3>{label}</h3>
          <p>{item[key]}</p>
        </section>
      ))}
    </div>
  );
}

// Imagens aparecem em miniatura (servidas pela própria API, mesma origem); os demais viram download.
export function Attachments({ items, base, onRemove }) {
  if (!items.length) return null;
  const images = items.filter((file) => ["png", "jpeg", "webp"].includes(file.type));
  const others = items.filter((file) => !images.includes(file));
  return (
    <div className="sg-files">
      {images.length > 0 && (
        <div className="sg-thumbs">
          {images.map((file) => (
            <figure key={file.id}>
              <a href={`${base}/${file.id}`} target="_blank" rel="noopener" title={`Abrir ${file.name}`}>
                <img src={`${base}/${file.id}`} alt={file.name} loading="lazy" />
              </a>
              <figcaption>
                <span>{file.name}</span>
                {onRemove && <IconButton label={`Remover ${file.name}`} icon={Trash2} onClick={() => onRemove(file)} />}
              </figcaption>
            </figure>
          ))}
        </div>
      )}
      {others.length > 0 && (
        <ul className="plain-list sg-docs">
          {others.map((file) => (
            <li key={file.id}>
              {file.type === "pdf" || file.type === "docx" ? <FileText size={18} aria-hidden="true" /> : <FileSpreadsheet size={18} aria-hidden="true" />}
              <a href={`${base}/${file.id}`} className="grow" download={file.name}>{file.name}</a>
              <span className="subtle">{fileSize(file.size)}</span>
              {onRemove && <IconButton label={`Remover ${file.name}`} icon={Trash2} onClick={() => onRemove(file)} />}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// Histórico e conversa. viewer: "autor" ou "gestao" (lado que aparece como "você").
export function Conversation({ events, viewer, onSend, placeholder }) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const send = async (event) => {
    event.preventDefault();
    if (!message.trim()) return;
    setBusy(true);
    setError("");
    try {
      await onSend(message.trim());
      setMessage("");
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="sg-conversation">
      <ol className="sg-events">
        {events.map((item) => {
          const mine = item.side === viewer;
          const who = mine ? "Você" : item.side === "gestao" ? `${displayName(item.actor)} · Gestão` : displayName(item.actor);
          if (item.kind === "comentario") {
            return (
              <li key={item.id} className={`sg-message${mine ? " mine" : ""}`}>
                <div className="sg-bubble">
                  <p>{item.body}</p>
                </div>
                <span className="meta">{who} · <time dateTime={item.created_at} title={formatDateTime(item.created_at)}>{timeAgo(item.created_at)}</time></span>
              </li>
            );
          }
          return (
            <li key={item.id} className="sg-log">
              <span>
                {item.kind === "criada" ? <><strong>{who}</strong> enviou a sugestão</> : (
                  <><strong>{who}</strong> mudou para <StatusBadge status={item.to} /></>
                )}
                <span className="subtle"> · <time dateTime={item.created_at} title={formatDateTime(item.created_at)}>{timeAgo(item.created_at)}</time></span>
              </span>
              {item.body && <p className="sg-log-note">{item.body}</p>}
            </li>
          );
        })}
      </ol>
      {onSend && (
        <form className="sg-reply" onSubmit={send}>
          {error && <div className="callout danger" role="alert">{error}</div>}
          <textarea
            className="textarea"
            value={message}
            maxLength={2000}
            rows={3}
            placeholder={placeholder}
            aria-label="Mensagem"
            onChange={(event) => setMessage(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) send(event); }}
          />
          <div className="row spread">
            <span className="subtle" style={{ fontSize: 12 }}>Ctrl + Enter envia</span>
            <Button type="submit" variant="primary" size="sm" icon={Send} loading={busy} disabled={!message.trim()}>Enviar</Button>
          </div>
        </form>
      )}
    </div>
  );
}
