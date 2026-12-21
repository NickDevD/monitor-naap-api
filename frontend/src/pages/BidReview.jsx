// Ficha "Pontos de atenção" de uma licitação: conferência automática para o contador (backend/mvp/bid_review.py).
import { AlertOctagon, AlertTriangle, ArrowLeft, CheckCircle2, ClipboardCopy, ExternalLink, FileText, HelpCircle, RefreshCw, Users } from "lucide-react";
import { api } from "../api.js";
import { useRouter } from "../router.jsx";
import { reviewPath } from "./bidReviewPath.js";
import {
  Badge, Button, Callout, Card, Empty, LoadingCard, Metric, formatCnpj, formatDate, formatDateTime, money, number, useLoad, useToast,
} from "../components/ui.jsx";

export { reviewPath };

const LEVELS = {
  alerta: { label: "Alerta", tone: "danger", icon: AlertOctagon },
  atencao: { label: "Conferir", tone: "warning", icon: AlertTriangle },
  indisponivel: { label: "Não conferido", tone: "neutral", icon: HelpCircle },
  ok: { label: "Conferido", tone: "success", icon: CheckCircle2 },
};

const SOURCES = { detail: "dados completos da contratação", items: "itens", documents: "arquivos" };

const amount = (value) => (value === null || value === undefined || value === "" ? "—" : money.format(Number(value)));

function summaryText(data) {
  const { purchase } = data;
  const lines = [
    `Pontos de atenção · ${purchase.organization ?? ""}`,
    `${purchase.modality ?? ""} · ${purchase.control ?? ""}`,
    purchase.title ?? "",
    `Valor estimado: ${amount(purchase.value)} · Publicação: ${formatDate(purchase.published)} · Propostas até: ${formatDateTime(purchase.deadline)}`,
    "",
    ...data.points.map((item) => `[${LEVELS[item.level].label}] ${item.title}: ${item.detail}${item.rule ? ` (Lei 14.133, ${item.rule})` : ""}`),
    "",
    `PNCP: ${purchase.portal_url}`,
    "Conferência automática feita pelo NAAP Monitor a partir de dados públicos do PNCP.",
  ];
  return lines.join("\n");
}

function Point({ item }) {
  const level = LEVELS[item.level];
  const Icon = level.icon;
  return (
    <li className="review-point">
      <span className={`review-icon ${item.level}`} aria-hidden="true"><Icon size={18} strokeWidth={1.9} /></span>
      <div>
        <div className="row" style={{ gap: 8 }}>
          <h3>{item.title}</h3>
          <Badge tone={level.tone}>{level.label}</Badge>
        </div>
        <p>{item.detail}</p>
        {item.rule && <span className="review-rule">Lei 14.133/2021 · {item.rule}</span>}
      </div>
    </li>
  );
}

function Row({ label, value }) {
  return <><dt>{label}</dt><dd>{value || "—"}</dd></>;
}

export default function BidReview() {
  const { path, navigate } = useRouter();
  const toast = useToast();
  const [, , , cnpj, year, sequence] = path.split("/");
  const valid = /^[A-Z0-9]{12}[0-9]{2}$/.test(cnpj ?? "") && /^\d{4}$/.test(year ?? "") && /^\d{1,10}$/.test(sequence ?? "");
  const { data, error, loading, reload } = useLoad(
    () => (valid ? api(`/api/licitacoes/ficha/${cnpj}/${year}/${sequence}`) : Promise.reject(new Error("Endereço de licitação inválido."))),
    [cnpj, year, sequence],
  );

  const back = () => (history.length > 1 ? history.back() : navigate("/licitacoes"));

  if (loading && !data) {
    return (
      <div className="page">
        <header className="page-head"><div><p className="overline">Pontos de atenção</p><h1>Conferindo a licitação…</h1>
          <p>Consultando o PNCP e o histórico do órgão. Pode levar alguns segundos.</p></div></header>
        <LoadingCard lines={5} />
      </div>
    );
  }
  if (error) {
    return (
      <div className="page">
        <Card>
          <Empty title="Não foi possível montar a ficha" action={<div className="row" style={{ justifyContent: "center" }}>
            <Button icon={ArrowLeft} onClick={back}>Voltar</Button>
            {valid && <Button variant="primary" icon={RefreshCw} onClick={reload}>Tentar novamente</Button>}
          </div>}>{error.message}</Empty>
        </Card>
      </div>
    );
  }

  const { purchase, counts, peers, documents, recent, clients, errors } = data;
  const failed = Object.keys(errors ?? {}).map((key) => SOURCES[key]).filter(Boolean);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(summaryText(data));
      toast("Resumo copiado. Cole no e-mail ou no relatório do cliente.");
    } catch {
      toast("Não foi possível copiar neste navegador.", "error");
    }
  };

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="overline">Pontos de atenção · {purchase.modality ?? "Contratação"}</p>
          <h1>{purchase.organization ?? formatCnpj(cnpj)}</h1>
          <p className="clamp-3">{purchase.title}</p>
          {clients.length > 0 && (
            <p className="row subtle" style={{ gap: 6, fontSize: 13 }}><Users size={14} aria-hidden="true" />Na sua carteira: {clients.join(", ")}</p>
          )}
        </div>
        <div className="row">
          <Button icon={ArrowLeft} onClick={back}>Voltar</Button>
          <Button icon={ClipboardCopy} onClick={copy}>Copiar resumo</Button>
          <a className="btn primary" href={purchase.portal_url} target="_blank" rel="noopener noreferrer">Abrir no PNCP <ExternalLink size={16} aria-hidden="true" /></a>
        </div>
      </header>

      <div className="grid enter" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))" }}>
        <Metric icon={AlertOctagon} tone="danger" label="Alertas" value={number.format(counts.alerta)} hint="Provável descumprimento" />
        <Metric icon={AlertTriangle} tone="gold" label="Conferir" value={number.format(counts.atencao)} hint="Merecem olhar no processo" />
        <Metric icon={CheckCircle2} tone="success" label="Conferidos" value={number.format(counts.ok)} hint="Sem problema aparente" />
        <Metric icon={HelpCircle} label="Não conferidos" value={number.format(counts.indisponivel)} hint="Faltou dado para concluir" />
      </div>

      {failed.length > 0 && (
        <Callout tone="warning">
          O PNCP não respondeu para {failed.join(", ")}. Os pontos que dependem disso aparecem como não conferidos.{" "}
          <button type="button" className="link-btn" onClick={reload}>Tentar novamente</button>
        </Callout>
      )}

      <div className="grid grid-main">
        <Card flush title="O que conferimos" description="Regras da Lei 14.133/2021 aplicadas aos dados públicos do PNCP.">
          <ul className="review-points">{data.points.map((item) => <Point key={item.title} item={item} />)}</ul>
          <p className="review-foot">
            Conferência automática gerada {formatDateTime(data.generated_at)}. Aponta onde olhar; não substitui a análise do processo.
          </p>
        </Card>

        <div className="grid" style={{ gap: "var(--s4)" }}>
          <Card title="Dados da contratação">
            <dl className="kv">
              <Row label="Controle PNCP" value={<span className="mono">{purchase.control}</span>} />
              <Row label="CNPJ" value={<span className="mono">{formatCnpj(purchase.cnpj ?? cnpj)}</span>} />
              <Row label="Unidade" value={purchase.unit} />
              <Row label="Município" value={[purchase.city, purchase.state].filter(Boolean).join(" / ")} />
              <Row label="Situação" value={purchase.status} />
              <Row label="Disputa" value={purchase.dispute} />
              <Row label="Amparo legal" value={purchase.legal_basis} />
              <Row label="Registro de preços" value={purchase.srp === null || purchase.srp === undefined ? null : purchase.srp ? "Sim" : "Não"} />
              <Row label="Valor estimado" value={<span className="num">{purchase.secret_budget > 1 && !Number(purchase.value) ? "Sigiloso" : amount(purchase.value)}</span>} />
              {Number(purchase.approved_value) > 0 && <Row label="Valor homologado" value={<span className="num">{amount(purchase.approved_value)}</span>} />}
              <Row label="Publicação" value={formatDateTime(purchase.published)} />
              {purchase.opening && <Row label="Abertura das propostas" value={formatDateTime(purchase.opening)} />}
              <Row label="Encerramento das propostas" value={formatDateTime(purchase.deadline)} />
              <Row label="Itens" value={purchase.items === null ? null
                : `${number.format(purchase.items)} (${number.format(purchase.materials)} bens · ${number.format(purchase.services)} serviços)`} />
              {purchase.criteria.length > 0 && <Row label="Critério de julgamento" value={purchase.criteria.join(", ")} />}
              {purchase.process && <Row label="Processo" value={purchase.process} />}
            </dl>
            {purchase.source_system && (
              <a className="btn ghost sm" style={{ marginTop: 12 }} href={purchase.source_system} target="_blank" rel="noopener noreferrer">
                Sistema de origem <ExternalLink size={14} aria-hidden="true" />
              </a>
            )}
          </Card>

          <Card title="Arquivos no PNCP" description={documents ? `${number.format(documents.length)} publicado(s)` : "Lista indisponível agora"}>
            {documents?.length ? (
              <ul className="entity-list">
                {documents.map((document) => (
                  <li key={document.number}>
                    <FileText size={18} aria-hidden="true" className="subtle" />
                    <div>
                      <a href={document.source_url} target="_blank" rel="noopener noreferrer"><strong>{document.title || `Documento ${document.number}`}</strong></a>
                      <span className="subtle">{[document.kind, document.published && formatDateTime(document.published)].filter(Boolean).join(" · ")}</span>
                    </div>
                  </li>
                ))}
              </ul>
            ) : <p className="muted">{documents ? "Nenhum arquivo publicado." : "Tente novamente em alguns minutos."}</p>}
          </Card>

          <Card title="Compras recentes do órgão" description={peers.count
            ? `Mediana de ${amount(peers.median)} em ${number.format(peers.count)} compras (${peers.basis}, 12 meses)`
            : "Base: compras que o monitor registrou nos últimos 12 meses"}>
            {recent.length ? (
              <ul className="list">
                {recent.map((item) => {
                  const target = reviewPath(item.control);
                  return (
                    <li key={item.control}>
                      <button type="button" className="list-item compact" disabled={!target} onClick={() => target && navigate(target)}>
                        <span className="grow">
                          <strong className="clamp">{item.title}</strong>
                          <span className="meta">{[item.modality, formatDate(item.published_at)].filter(Boolean).join(" · ")}</span>
                        </span>
                        <span className="num" style={{ fontSize: 13, fontWeight: 700 }}>{amount(item.value)}</span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            ) : <p className="muted">O monitor ainda não registrou outras compras deste órgão.</p>}
          </Card>
        </div>
      </div>
    </div>
  );
}
