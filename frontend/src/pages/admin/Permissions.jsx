// Gestão > Perfis e permissões (migração 0029) e catálogo de notificações (migração 0034).
// Regra: chave geral da ferramenta (página Ferramentas) E (exceção da pessoa OU padrão do perfil).
// Cada notificação controlada é uma chave própria (tipo "notificacao"), descrita pelo catálogo do servidor.
import { useMemo, useState } from "react";
import {
  BadgeCheck, Bell, CalendarRange, Landmark, FileSearch, FileSpreadsheet, FileText, Inbox, ListChecks, Percent, RotateCcw, Scale, GitCompareArrows,
  Search, SlidersHorizontal, TrendingUp, Workflow,
} from "lucide-react";
import { api } from "../../api.js";
import { Link } from "../../router.jsx";
import {
  Badge, Button, Callout, Card, Dialog, Empty, LoadingCard, ROLE, displayName, initials, useLoad, useToast,
} from "../../components/ui.jsx";

export const PROFILES = [
  ["contador", "Contador", "contador"],
  ["lider", "Contador-líder", "lider"],
  ["diretor-financeiro", "Diretor financeiro", "diretor"],
];
const PROFILE_LABEL = Object.fromEntries(PROFILES.map(([key, label]) => [key, label]));
const PROFILE_TONE = Object.fromEntries(PROFILES.map(([key, , tone]) => [key, tone]));

export const FEATURES = {
  "consulta-pncp": { group: "Licitações e contratos", name: "Licitações", icon: FileSearch, summary: "Consulta ao PNCP, documentos do edital e ficha de pontos de atenção." },
  "prazos-licitacao": { group: "Licitações e contratos", name: "Prazos de propostas", icon: CalendarRange, summary: "Calculadora do art. 55 da Lei 14.133." },
  "limites-dispensa": { group: "Licitações e contratos", name: "Limites de dispensa", icon: Scale, summary: "Saldo do exercício frente aos limites do art. 75." },
  "reajuste-contratual": { group: "Licitações e contratos", name: "Reajuste contratual", icon: TrendingUp, summary: "Índice acumulado e novo valor do contrato." },
  "analise-balancos": { group: "Produção contábil", name: "Análise de balanços", icon: FileSpreadsheet, summary: "Leitura dos demonstrativos, indicadores e conferências." },
  "notas-explicativas": { group: "Produção contábil", name: "Notas explicativas", icon: FileText, summary: "Ficha da entidade, modelos e exportação para o Word." },
  "conciliacao-reinf": { group: "Produção contábil", name: "Conciliação Reinf", icon: GitCompareArrows, summary: "Eventos R-4010 x relatório de empenhos pagos, antes da transmissão." },
  "indices-constitucionais": { group: "Produção contábil", name: "Índices constitucionais", icon: Percent, summary: "Educação, saúde, Fundeb e pessoal pela LRF." },
  "validador-cnpj": { group: "Produção contábil", name: "Validador de CNPJ", icon: BadgeCheck, summary: "Conferência de dígitos em lote." },
  rotinas: { group: "Equipe e consulta", name: "Rotinas e POPs", icon: ListChecks, summary: "Checklists, procedimentos padrão e base de conhecimento." },
  solicitacoes: { group: "Equipe e consulta", name: "Solicitações", icon: Inbox, summary: "Pedidos entre colegas e os alertas de resposta." },
  organograma: { group: "Equipe e consulta", name: "Organograma", icon: Workflow, summary: "Diretoria, líderes e equipes com cargo, carteira e quem está online." },
  "situacao-fiscal": { group: "Equipe e consulta", name: "Situação fiscal", icon: Landmark, summary: "CAUC e entregas no Siconfi dos municípios da carteira (diretor: todos os clientes)." },
};

const GROUPS = ["Licitações e contratos", "Produção contábil", "Equipe e consulta", "Notificações"];

/** Descrição das notificações vem do catálogo do servidor (fonte única para Perfil e Gestão). */
function registerNotifications(items = []) {
  for (const item of items) {
    if (item.feature) {
      FEATURES[item.feature] = { group: "Notificações", name: item.name, icon: Bell, summary: item.description, source: item.source, frequency: item.frequency };
    }
  }
}

function grouped(keys) {
  return GROUPS.map((group) => [group, keys.filter((key) => FEATURES[key]?.group === group)]).filter(([, items]) => items.length);
}

function FeatureName({ feature, off }) {
  const meta = FEATURES[feature] ?? { name: feature, summary: "", icon: SlidersHorizontal };
  return (
    <div className="row" style={{ gap: 12, flexWrap: "nowrap", alignItems: "flex-start" }}>
      <span className="metric-icon" aria-hidden="true"><meta.icon size={18} /></span>
      <div>
        <strong>{meta.name}</strong> {off && <Badge tone="warning">Desligada para todos</Badge>}
        <div className="meta subtle">{meta.summary}</div>
        {meta.source && <div className="meta subtle">Fonte: {meta.source} · {meta.frequency}</div>}
      </div>
    </div>
  );
}

function ProfileMatrix({ data, onChange }) {
  const toast = useToast();
  const [busy, setBusy] = useState("");
  const toggle = async (profile, feature, enabled) => {
    const key = `${profile}:${feature}`;
    setBusy(key);
    try {
      await api(`/api/gestao/permissoes/perfis/${profile}/${feature}`, { method: "PUT", body: { enabled } });
      toast(`${FEATURES[feature]?.name ?? feature} ${enabled ? "liberada" : "retirada"} para ${PROFILE_LABEL[profile].toLowerCase()}.`);
      onChange();
    } catch (failure) {
      toast(failure.message, "error");
    } finally {
      setBusy("");
    }
  };
  return (
    <Card title="Padrão por perfil" description="O que cada perfil recebe ao entrar. Vale para todas as pessoas do perfil, exceto as que têm ajuste próprio." flush>
      <div className="table-wrap">
        <table className="table responsive permission-matrix">
          <thead>
            <tr><th>Função</th>{PROFILES.map(([key, label]) => <th key={key} className="c">{label}</th>)}</tr>
          </thead>
          {grouped(data.features).map(([group, keys]) => (
            <tbody key={group}>
              <tr className="matrix-group"><th colSpan={PROFILES.length + 1} scope="colgroup">{group}</th></tr>
              {keys.map((feature) => {
                const off = data.global[feature] === false;
                return (
                  <tr key={feature} className={off ? "muted-row" : undefined}>
                    <td className="primary-cell"><FeatureName feature={feature} off={off} /></td>
                    {PROFILES.map(([profile, label]) => (
                      <td key={profile} data-label={label} className="c">
                        <input
                          type="checkbox" role="switch" className="switch"
                          checked={Boolean(data.profiles[profile]?.[feature])}
                          disabled={busy === `${profile}:${feature}`}
                          onChange={(event) => toggle(profile, feature, event.target.checked)}
                          aria-label={`${FEATURES[feature]?.name ?? feature} para ${label}`}
                        />
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          ))}
        </table>
      </div>
    </Card>
  );
}

const STATES = [["inherit", "Padrão do perfil"], ["allow", "Liberar"], ["deny", "Bloquear"]];
const stateOf = (overrides, feature) => (feature in overrides ? (overrides[feature] ? "allow" : "deny") : "inherit");

function PersonDialog({ person, data, onClose, onChange }) {
  const toast = useToast();
  const [busy, setBusy] = useState("");
  const defaults = data.profiles[person.profile] ?? {};
  const set = async (feature, state) => {
    setBusy(feature);
    try {
      const enabled = state === "inherit" ? null : state === "allow";
      await api(`/api/gestao/permissoes/pessoas/${person.username}/${feature}`, { method: "PUT", body: { enabled } });
      toast(state === "inherit" ? "Voltou ao padrão do perfil." : `${FEATURES[feature]?.name ?? feature} ${enabled ? "liberada" : "bloqueada"} para ${displayName(person.name)}.`);
      await onChange();
    } catch (failure) {
      toast(failure.message, "error");
    } finally {
      setBusy("");
    }
  };
  const reset = async () => {
    for (const feature of Object.keys(person.overrides)) await set(feature, "inherit");
  };
  return (
    <Dialog wide title={`Permissões · ${displayName(person.name)}`} onClose={onClose}
      footer={<>
        {Object.keys(person.overrides).length > 0 && <Button icon={RotateCcw} disabled={Boolean(busy)} onClick={reset}>Voltar tudo ao padrão</Button>}
        <Button variant="primary" onClick={onClose}>Concluir</Button>
      </>}>
      <div className="stack">
        <p className="subtle">
          {person.group} · perfil <strong>{PROFILE_LABEL[person.profile]}</strong>. Para trocar o perfil, use
          {" "}<Link to="/gestao/pessoas">Pessoas e acessos</Link>. Cada ajuste vale na próxima tela que a pessoa abrir.
        </p>
        {grouped(data.features).map(([group, keys]) => (
          <section key={group} className="stack" style={{ gap: 8 }}>
            <h3 className="overline">{group}</h3>
            {keys.map((feature) => {
              const current = stateOf(person.overrides, feature);
              const off = data.global[feature] === false;
              const result = person.features.includes(feature);
              return (
                <div key={feature} className="pref-row permission-row">
                  <div className="grow">
                    <FeatureName feature={feature} off={off} />
                    <small className="subtle">
                      Padrão do perfil: {defaults[feature] ? "liberada" : "sem acesso"} · Resultado: <strong>{result ? "liberada" : "sem acesso"}</strong>
                    </small>
                  </div>
                  <div className="segmented" role="group" aria-label={`${FEATURES[feature]?.name ?? feature} para ${displayName(person.name)}`}>
                    {STATES.map(([state, label]) => (
                      <button key={state} type="button" aria-pressed={current === state} disabled={Boolean(busy)} onClick={() => current !== state && set(feature, state)}>{label}</button>
                    ))}
                  </div>
                </div>
              );
            })}
          </section>
        ))}
      </div>
    </Dialog>
  );
}

function PeopleOverrides({ data, onChange }) {
  const [query, setQuery] = useState(() => new URLSearchParams(location.search).get("pessoa") ?? "");
  const [onlyCustom, setOnlyCustom] = useState(false);
  const [editing, setEditing] = useState(null);
  const people = useMemo(() => data.people.filter((person) => {
    const text = `${person.name} ${person.username} ${person.group}`.toLowerCase();
    return (!query.trim() || text.includes(query.trim().toLowerCase())) && (!onlyCustom || Object.keys(person.overrides).length);
  }), [data.people, query, onlyCustom]);
  const custom = data.people.filter((person) => Object.keys(person.overrides).length).length;
  const current = editing && data.people.find((person) => person.username === editing);

  return (
    <Card title="Ajustes por pessoa" description="Libere uma função ou notificação para quem precisa (ex.: um contador que acompanha licitações) ou bloqueie para alguém do perfil." flush>
      <div className="spread" style={{ padding: "0 24px 16px", alignItems: "flex-end" }}>
        <div className="input-icon" style={{ width: "min(360px, 100%)" }}>
          <Search size={18} aria-hidden="true" />
          <input className="input" type="search" placeholder="Buscar por nome, login ou grupo" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Buscar pessoa" />
        </div>
        <div className="segmented" role="group" aria-label="Filtrar pessoas">
          <button type="button" aria-pressed={!onlyCustom} onClick={() => setOnlyCustom(false)}>Todas ({data.people.length})</button>
          <button type="button" aria-pressed={onlyCustom} onClick={() => setOnlyCustom(true)}>Com ajustes ({custom})</button>
        </div>
      </div>
      {data.people.length === 0 ? (
        <Empty title="Nenhuma pessoa ativa" action={<Link className="btn primary" to="/gestao/mapa">Cadastrar no Mapa de grupos</Link>}>Os ajustes aparecem aqui depois do cadastro das pessoas.</Empty>
      ) : people.length === 0 ? <Empty title={onlyCustom ? "Ninguém com ajuste próprio" : "Ninguém corresponde à busca"} /> : (
        <div className="table-wrap">
          <table className="table responsive">
            <thead><tr><th>Pessoa</th><th>Perfil</th><th>Ajustes</th><th className="r" aria-label="Ações" /></tr></thead>
            <tbody>
              {people.map((person) => {
                const overrides = Object.entries(person.overrides);
                return (
                  <tr key={person.username}>
                    <td className="person-cell">
                      <div className="row" style={{ gap: 12, flexWrap: "nowrap" }}>
                        <span className="avatar sm plum" aria-hidden="true">{initials(person.name)}</span>
                        <div style={{ minWidth: 0 }}><strong>{displayName(person.name)}</strong><div className="meta subtle">{person.group} · <span className="mono">{person.username}</span></div></div>
                      </div>
                    </td>
                    <td data-label="Perfil"><Badge tone={PROFILE_TONE[person.profile]}>{ROLE[PROFILE_TONE[person.profile]]?.short}</Badge></td>
                    <td data-label="Ajustes">
                      {overrides.length === 0 ? <span className="subtle">Padrão do perfil</span> : (
                        <span className="chips">
                          {overrides.map(([feature, enabled]) => (
                            <Badge key={feature} tone={enabled ? "success" : "danger"}>{enabled ? "+" : "−"} {FEATURES[feature]?.name ?? feature}</Badge>
                          ))}
                        </span>
                      )}
                    </td>
                    <td data-label="Ações" className="r"><Button size="sm" variant="ghost" icon={SlidersHorizontal} onClick={() => setEditing(person.username)}>Ajustar</Button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {current && <PersonDialog person={current} data={data} onClose={() => setEditing(null)} onChange={onChange} />}
    </Card>
  );
}

function NotificationCatalog({ data }) {
  return (
    <Card title="Catálogo de notificações" description="O que cada notificação representa, de onde vem o dado e quem recebe por padrão. Notificação não liberada nem aparece no perfil da pessoa." flush>
      <div className="table-wrap">
        <table className="table responsive">
          <thead><tr><th>Notificação</th><th>Fonte e frequência</th><th>Canais</th><th>Liberação padrão</th></tr></thead>
          <tbody>
            {data.notifications.map((item) => (
              <tr key={item.topic}>
                <td className="primary-cell"><strong>{item.name}</strong><div className="meta subtle">{item.description}</div></td>
                <td data-label="Fonte">{item.source}<div className="meta subtle">{item.frequency}</div></td>
                <td data-label="Canais">{item.external ? "Sino e canais externos" : "Só sino"}</td>
                <td data-label="Padrão">
                  {item.mandatory ? <Badge tone="neutral">Obrigatória para todos</Badge> : (
                    <span className="chips">
                      {PROFILES.filter(([key]) => data.profiles[key]?.[item.feature]).map(([key, label, tone]) => <Badge key={key} tone={tone}>{label}</Badge>)}
                      {!PROFILES.some(([key]) => data.profiles[key]?.[item.feature]) && <span className="subtle">Só por ajuste individual</span>}
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export default function Permissions() {
  const matrix = useLoad(() => api("/api/gestao/permissoes"));
  const data = matrix.data;
  if (data) registerNotifications(data.notifications);
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="overline">Administração</p>
          <h1>Perfis e permissões</h1>
          <p>Escolha as ferramentas, funções e notificações de cada perfil e ajuste pessoa a pessoa quando alguém precisar de algo diferente.</p>
        </div>
      </header>
      <Callout tone="info">
        Uma função aparece para a pessoa quando está ligada na página <Link to="/ferramentas">Ferramentas</Link> (chave geral)
        e liberada pelo perfil ou por um ajuste próprio. O servidor confere a mesma regra em cada acesso e nos alertas enviados.
      </Callout>
      {matrix.loading && !data ? <LoadingCard lines={8} /> : matrix.error ? (
        <Card><Empty title="Não foi possível carregar as permissões">{matrix.error.message}</Empty></Card>
      ) : (
        <div className="stack enter" style={{ gap: 24 }}>
          <ProfileMatrix data={data} onChange={matrix.reload} />
          <PeopleOverrides data={data} onChange={matrix.reload} />
          <NotificationCatalog data={data} />
        </div>
      )}
    </div>
  );
}
