// Organograma das equipes (migração 0030): diretoria no topo, líderes e contadores por grupo,
// com cargo, carteira e presença. Atualiza sozinho a cada minuto.
import { useEffect, useMemo, useState } from "react";
import { Briefcase, Search, Users } from "lucide-react";
import { api } from "../api.js";
import { useProfile } from "../App.jsx";
import { Link } from "../router.jsx";
import { Badge, Card, Dialog, Empty, LoadingCard, ROLE, displayName, groupColor, initials, number, timeAgo, useLoad } from "../components/ui.jsx";

const PRESENCE = {
  online: { label: "Online", tone: "success" },
  ausente: { label: "Ausente", tone: "warning" },
  offline: { label: "Offline", tone: "neutral" },
};
const PROFILE_ROLE = { "diretor-financeiro": "diretor", lider: "lider", contador: "contador" };

const fold = (value = "") => value.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

function presenceText(person) {
  if (person.presence === "online") return "Online agora";
  if (person.presence === "ausente") return "Com o sistema aberto, sem uso recente";
  return person.last_seen_at ? `Visto ${timeAgo(person.last_seen_at)}` : "Ainda não acessou";
}

function PersonCard({ person, onOpen, dim }) {
  const role = PROFILE_ROLE[person.profile];
  return (
    <button type="button" className={`org-card ${role}${dim ? " dim" : ""}`} onClick={() => onOpen(person)}
      aria-label={`${displayName(person.name)}, ${person.job_title || ROLE[role].label}, ${PRESENCE[person.presence].label}`}>
      <span className="org-avatar" aria-hidden="true">
        {initials(person.name)}
        <i className={`org-dot ${person.presence}`} />
      </span>
      <span className="org-body">
        <strong className="org-name">{displayName(person.name)}</strong>
        <span className="org-title">{person.job_title || ROLE[role].label}</span>
        <span className="org-meta" title={`${person.clients} ${person.clients === 1 ? "cliente na carteira" : "clientes na carteira"}`}>
          <Briefcase size={12} aria-hidden="true" /> {number.format(person.clients)}
          <span aria-hidden="true">·</span>
          {person.presence === "offline" ? (person.last_seen_at ? `visto ${timeAgo(person.last_seen_at)}` : "nunca acessou") : PRESENCE[person.presence].label}
        </span>
      </span>
    </button>
  );
}

function PersonDialog({ person, admin, onClose }) {
  const role = PROFILE_ROLE[person.profile];
  return (
    <Dialog title={displayName(person.name)} onClose={onClose}
      footer={admin ? <Link className="btn secondary" to="/gestao/pessoas">Editar em Pessoas e acessos</Link> : null}>
      <dl className="kv">
        <dt>Cargo</dt><dd>{person.job_title || "Não informado"}</dd>
        <dt>Perfil</dt><dd><Badge tone={role}>{ROLE[role].label}</Badge></dd>
        <dt>Grupo</dt><dd>{person.group}</dd>
        <dt>Carteira</dt><dd>{person.clients === 1 ? "1 cliente atribuído" : `${number.format(person.clients)} clientes atribuídos`}</dd>
        <dt>Presença</dt><dd><Badge tone={PRESENCE[person.presence].tone}>{PRESENCE[person.presence].label}</Badge> <span className="subtle">{presenceText(person)}</span></dd>
      </dl>
    </Dialog>
  );
}

export default function OrgChart() {
  const profile = useProfile();
  const chart = useLoad(() => api("/api/organograma"));
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState("");
  const [onlyOnline, setOnlyOnline] = useState(false);
  const [open, setOpen] = useState(null);
  const data = chart.data;

  useEffect(() => {
    const timer = setInterval(chart.reload, 60000);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const everyone = useMemo(() => (data ? [...data.directors, ...data.groups.flatMap((item) => [...item.leads, ...item.members])] : []), [data]);
  const counts = useMemo(() => everyone.reduce((acc, person) => ({ ...acc, [person.presence]: (acc[person.presence] ?? 0) + 1 }), {}), [everyone]);
  const match = (person) => (!query.trim() || fold(`${person.name} ${person.job_title ?? ""}`).includes(fold(query.trim())))
    && (!onlyOnline || person.presence !== "offline");
  const filtering = Boolean(query.trim()) || onlyOnline;
  const groups = (data?.groups ?? []).filter((item) => !group || item.id === group);

  const card = (person) => <PersonCard key={person.username} person={person} onOpen={setOpen} dim={filtering && !match(person)} />;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="overline">Equipes</p>
          <h1>Organograma</h1>
          <p>Diretoria, lideranças e contadores de cada grupo, com cargo, tamanho da carteira e quem está usando o sistema agora.</p>
        </div>
      </header>

      {chart.loading && !data ? <LoadingCard lines={8} /> : chart.error && !data ? (
        <Card><Empty title="Não foi possível carregar o organograma">{chart.error.message}</Empty></Card>
      ) : everyone.length === 0 ? (
        <Card><Empty title="Nenhuma pessoa ativa" action={profile.role === "admin" && <Link className="btn primary" to="/gestao/mapa">Cadastrar no Mapa de grupos</Link>}>O organograma é montado a partir das pessoas cadastradas nos grupos.</Empty></Card>
      ) : (
        <>
          <div className="org-toolbar">
            <div className="input-icon" style={{ width: "min(320px, 100%)" }}>
              <Search size={18} aria-hidden="true" />
              <input className="input" type="search" placeholder="Buscar por nome ou cargo" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Buscar pessoa" />
            </div>
            <select className="select" value={group} onChange={(event) => setGroup(event.target.value)} aria-label="Grupo" style={{ width: "auto" }}>
              <option value="">Todos os grupos</option>
              {data.groups.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
            <label className="check" style={{ minHeight: 0, fontSize: 14 }}>
              <input type="checkbox" role="switch" className="switch" checked={onlyOnline} onChange={(event) => setOnlyOnline(event.target.checked)} />
              Destacar quem está no sistema
            </label>
            <div className="org-legend" aria-label="Presença agora">
              {Object.entries(PRESENCE).map(([key, item]) => (
                <span key={key}><i className={`org-dot ${key}`} aria-hidden="true" />{item.label} <b>{number.format(counts[key] ?? 0)}</b></span>
              ))}
            </div>
          </div>

          <div className="org-canvas enter">
            <section className="org-tier org-top" aria-label="Diretoria">
              {data.directors.length ? (
                <>
                  <span className="org-tier-label">Diretoria</span>
                  <div className="org-row">{data.directors.map(card)}</div>
                </>
              ) : (
                <div className="org-root"><span className="emblem" aria-hidden="true"><i /><i /><i /></span><strong>Grupo NAAP</strong></div>
              )}
            </section>
            {groups.length > 0 && (
              <div className="org-groups" style={{ "--cols": groups.length }}>
                {groups.map((item) => (
                  <section key={item.id} className="org-group" aria-label={item.name} data-group-color={groupColor(item, data.groups.indexOf(item))}>
                    <header className="org-group-head">
                      <Users size={15} aria-hidden="true" />
                      <strong>{item.name}</strong>
                      <span className="subtle">{number.format(item.leads.length + item.members.length)}</span>
                    </header>
                    {item.leads.length > 0 && <div className="org-stack">{item.leads.map(card)}</div>}
                    {item.members.length > 0 && <div className={`org-stack members${item.leads.length ? "" : " no-lead"}`}>{item.members.map(card)}</div>}
                  </section>
                ))}
              </div>
            )}
          </div>
          <p className="subtle" style={{ fontSize: 13 }}>
            Online: usou o sistema nos últimos 5 minutos. Ausente: está com o sistema aberto, mas parado. A lista se atualiza sozinha a cada minuto.
          </p>
        </>
      )}
      {open && <PersonDialog person={open} admin={profile.role === "admin"} onClose={() => setOpen(null)} />}
    </div>
  );
}
