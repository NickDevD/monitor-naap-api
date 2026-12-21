import { useEffect, useState } from "react";
import {
  Bell, BarChart3, Briefcase, Building2, Calculator, CalendarClock, ChevronDown, ChevronsLeft, ChevronsRight, Cpu, DatabaseBackup, FileSearch, FileSpreadsheet, FileText, Home, Inbox, LayoutGrid,
  ClipboardCheck, Gauge, History, ScrollText, GitCompareArrows, Landmark, Lightbulb, ListChecks, LogOut, Megaphone, Menu, MoreHorizontal, Network, ShieldCheck, SlidersHorizontal, Users, Workflow, Wrench,
} from "lucide-react";
import { api, signOut } from "../api.js";
import { canUse, useProfile } from "../App.jsx";
import { Link, useRouter } from "../router.jsx";
import AlertsMenu from "./AlertsMenu.jsx";
import { IconButton, RoleBadge, displayName, initials } from "./ui.jsx";

// Menu agrupado pelo ciclo de trabalho: entrada e carteira, produzir, falar com a equipe e consultar.
// Grupo sem título (null) fica no topo, sem rótulo. Link: [href, rótulo, ícone, contador, função exigida].
// Links cuja função não está liberada para a pessoa somem; grupo sem links também.
const CARTEIRA = ["/carteira", "Minha carteira", Briefcase];
const BIDS = ["/licitacoes", "Licitações", FileSearch, null, "consulta-pncp"];
const ORG = ["/organograma", "Organograma", Workflow, null, "organograma"];
const FISCAL = ["/situacao-fiscal", "Situação fiscal", Landmark, null, "situacao-fiscal"];
const WORK = {
  producao: ["Produção contábil", [
    ["/balancos", "Análise de balanços", FileSpreadsheet, null, "analise-balancos"],
    ["/notas", "Notas explicativas", FileText, null, "notas-explicativas"],
    ["/reinf", "Conciliação Reinf", GitCompareArrows, null, "conciliacao-reinf"],
    BIDS,
  ]],
  equipe: ["Equipe", [
    ["/avisos", "Avisos", Megaphone, "notices"],
    ["/solicitacoes", "Solicitações", Inbox, "requests", "solicitacoes"],
    ORG,
  ]],
  consulta: ["Consulta", [
    ["/rotinas", "Rotinas e POPs", ListChecks, "routines", "rotinas"],
    ["/ferramentas", "Ferramentas", Wrench],
  ]],
};

const NAV = {
  admin: [
    [null, [["/", "Central técnica", Gauge]]],
    ["Pessoas e clientes", [
      ["/gestao/operacao", "Visão da operação", LayoutGrid],
      ["/gestao/mapa", "Mapa de grupos", Network],
      ["/gestao/pessoas", "Pessoas e acessos", Users],
      ["/gestao/permissoes", "Perfis e permissões", SlidersHorizontal],
      ["/organograma", "Organograma", Workflow],
      ["/gestao/estrutura", "Clientes", Building2],
    ]],
    ["Comunicação", [
      ["/avisos", "Avisos", Megaphone, "notices"],
      ["/gestao/sugestoes", "Sugestões", Lightbulb, "suggestions"],
    ]],
    // Licitações não aparece aqui: o admin testa e administra pela página Ferramentas (Consulta ao PNCP).
    ["Padrões e ferramentas", [
      ["/gestao/rotinas", "Procedimentos padrão", ClipboardCheck, "routines"],
      ["/ferramentas", "Ferramentas", Wrench],
    ]],
    ["Sistema", [
      ["/gestao/administradores", "Administradores", ShieldCheck],
      ["/gestao/logs", "Logs técnicos", ScrollText],
      ["/gestao/atividade", "Atividade das equipes", History],
      ["/gestao/ia", "Consumo de IA", Cpu],
      ["/gestao/backup", "Backup e restauração", DatabaseBackup],
    ]],
  ],
  lider: [
    [null, [["/", "Painel", Home], CARTEIRA, FISCAL]],
    WORK.producao,
    ["Equipe", WORK.equipe[1].filter((link) => link !== ORG)],
    ["Liderança", [
      ["/equipe", "Minha equipe", Users],
      ORG,
      ["/relatorios", "Relatórios", BarChart3],
    ]],
    WORK.consulta,
  ],
  contador: [
    [null, [["/", "Meu dia", Home], CARTEIRA, FISCAL]],
    WORK.producao,
    WORK.equipe,
    WORK.consulta,
  ],
  // Diretor financeiro: licitações e contratos de todos os clientes da empresa, mais a carteira própria.
  diretor: [
    [null, [["/", "Painel da diretoria", LayoutGrid], CARTEIRA, FISCAL]],
    ["Licitações e contratos", [
      ["/diretoria/prazos", "Prazos e contratos", CalendarClock],
      BIDS,
      ["/ferramentas", "Calculadoras", Calculator],
    ]],
    ["Equipe", WORK.equipe[1]],
    // Só aparecem se a Gestão liberar para o diretor.
    ["Produção contábil", WORK.producao[1].filter((link) => link !== BIDS)],
    ["Consulta", WORK.consulta[1].filter(([href]) => href !== "/ferramentas")],
  ],
};

// Barra inferior do celular (o restante fica em "Menu").
const TABS = {
  admin: [["/", "Central", Gauge], ["/gestao/logs", "Logs", ScrollText], ["/gestao/pessoas", "Pessoas", Users], ["/avisos", "Avisos", Megaphone, "notices"]],
  lider: [["/", "Painel", Home], ["/equipe", "Equipe", Users], ["/avisos", "Avisos", Megaphone, "notices"], ["/solicitacoes", "Pedidos", Inbox, "requests", "solicitacoes"]],
  contador: [["/", "Meu dia", Home], ["/carteira", "Carteira", Briefcase], ["/avisos", "Avisos", Megaphone, "notices"], ["/solicitacoes", "Pedidos", Inbox, "requests", "solicitacoes"]],
  diretor: [["/", "Painel", LayoutGrid], ["/diretoria/prazos", "Prazos", CalendarClock], ["/licitacoes", "Licitações", FileSearch, null, "consulta-pncp"], ["/avisos", "Avisos", Megaphone, "notices"]],
};

export const SEEN_KEY = "naap-avisos-vistos";

// Presença para o organograma: um sinal por minuto com a aba aberta; "ativo" = uso nos últimos 5 minutos.
function usePresence(role) {
  useEffect(() => {
    if (role === "admin") return undefined;
    let lastInput = Date.now();
    const touch = () => { lastInput = Date.now(); };
    const events = ["pointerdown", "keydown", "scroll", "pointermove"];
    events.forEach((name) => window.addEventListener(name, touch, { passive: true }));
    const send = () => {
      const active = document.visibilityState === "visible" && Date.now() - lastInput < 5 * 60000;
      api("/api/presenca", { method: "POST", body: { active } }).catch(() => {});
    };
    send();
    const timer = setInterval(send, 60000);
    const onVisible = () => { if (document.visibilityState === "visible") { touch(); send(); } };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      events.forEach((name) => window.removeEventListener(name, touch));
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [role]);
}

// Contadores do menu e do sino. Não dependem da tela aberta: trocar de página não repete as consultas
// (antes eram 3 ou 4 chamadas em sequência a cada clique no menu). Atualiza a cada minuto e nos eventos das telas.
function useCounts(profile, path) {
  const { role } = profile;
  const requestsOn = canUse(profile, "solicitacoes");
  const routinesOn = canUse(profile, "rotinas");
  const [counts, setCounts] = useState({ noticeTimes: [], requests: 0, suggestions: 0, routines: 0 });
  useEffect(() => {
    let active = true;
    const load = async () => {
      try {
        // As consultas são independentes: saem juntas em vez de uma esperando a outra.
        const [notices, requests, suggestions, routines] = await Promise.all([
          api("/api/avisos"),
          role !== "admin" && requestsOn
            ? api("/api/solicitacoes").then((data) => data.received.filter((item) => item.status === "pending").length)
            : 0,
          // Sugestões: para a Gestão, as que têm novidade do autor; para o autor, respostas e mudanças de status.
          api(role === "admin" ? "/api/gestao/sugestoes" : "/api/sugestoes").catch(() => [])
            .then((items) => items.filter((item) => item.unread).length),
          // Rotinas: para a Gestão, propostas de padrão pendentes; para o contador, rotinas atribuídas em aberto.
          role === "admin"
            ? api("/api/gestao/rotinas").catch(() => []).then((items) => items.filter((item) => item.proposal === "pendente").length)
            : routinesOn ? api("/api/rotinas/resumo").catch(() => ({ assigned_open: 0 })).then((data) => data.assigned_open) : 0,
        ]);
        const noticeTimes = notices.filter((item) => !item.mine).map((item) => new Date(item.created_at).getTime());
        if (active) setCounts({ noticeTimes, requests, suggestions, routines });
      } catch { /* contadores são opcionais */ }
    };
    load();
    const timer = setInterval(load, 60000);
    window.addEventListener("naap-sugestoes", load);
    window.addEventListener("naap-rotinas", load);
    return () => {
      active = false;
      clearInterval(timer);
      window.removeEventListener("naap-sugestoes", load);
      window.removeEventListener("naap-rotinas", load);
    };
  }, [role, requestsOn, routinesOn]);
  // Avisos não vistos: recalculado a cada troca de tela (a página de Avisos grava quando foi vista), sem nova consulta.
  const seen = Number(localStorage.getItem(SEEN_KEY) || 0);
  const notices = path === "/avisos" ? 0 : counts.noticeTimes.filter((time) => time > seen).length;
  return { notices, requests: counts.requests, suggestions: counts.suggestions, routines: counts.routines };
}

export default function Shell({ title, children }) {
  const profile = useProfile();
  const { path } = useRouter();
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("naap-nav") === "collapsed");
  const [open, setOpen] = useState(false);
  const [scrolled, setScrolled] = useState(false);
  const counts = useCounts(profile, path);
  usePresence(profile.role);
  const visible = (links) => links.filter((link) => canUse(profile, link[4]));
  const nav = NAV[profile.role].map(([group, links]) => [group, visible(links)]).filter(([, links]) => links.length);
  const isCurrent = (href) => (href === "/" ? path === "/" : path === href || path.startsWith(href + "/"));
  // Seções em acordeão: só o grupo da tela atual abre sozinho; os demais abrem com um clique.
  // Fora de qualquer seção (ex.: Painel), abre a primeira, que é a de trabalho do dia a dia.
  const currentGroup = nav.find(([group, links]) => group && links.some(([href]) => isCurrent(href)))?.[0] ?? null;
  const defaultGroup = currentGroup ?? nav.find(([group]) => group)?.[0] ?? null;
  const [openGroup, setOpenGroup] = useState(defaultGroup);
  useEffect(() => { setOpenGroup(defaultGroup); }, [defaultGroup, path]);

  useEffect(() => { setOpen(false); }, [path]);
  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 4);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => event.key === "Escape" && setOpen(false);
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);
  useEffect(() => { document.title = `${title} · NAAP Monitor`; }, [title]);

  const toggleCollapsed = () => {
    setCollapsed((value) => {
      localStorage.setItem("naap-nav", value ? "expanded" : "collapsed");
      return !value;
    });
  };

  const leave = async () => {
    await signOut().catch(() => {});
    location.replace("/");
  };

  const count = (key) => (key ? counts[key] : 0);

  return (
    <div className={`app role-${profile.role}${collapsed ? " collapsed" : ""}`}>
      <a className="skip" href="#conteudo">Ir para o conteúdo</a>
      <aside className={`sidebar${open ? " open" : ""}`} aria-label="Navegação principal">
        <Link to="/" className="brand" aria-label="NAAP Monitor, início">
          <span className="emblem" aria-hidden="true"><i /><i /><i /></span>
          <span className="brand-name">NAAP <b>Monitor</b></span>
        </Link>
        <nav>
          {nav.map(([group, links], index) => {
            const panelId = `nav-${index}`;
            const expanded = !group || collapsed || openGroup === group;
            const pending = links.reduce((sum, [, , , badge]) => sum + count(badge), 0);
            const renderLinks = () => links.map(([href, label, Icon, badge]) => (
                <a
                  key={href}
                  href={href}
                  className="nav-link"
                  title={collapsed ? label : undefined}
                  aria-current={isCurrent(href) ? "page" : undefined}
                  onClick={(event) => {
                    if (event.metaKey || event.ctrlKey) return;
                    event.preventDefault();
                    history.pushState(null, "", href);
                    dispatchEvent(new PopStateEvent("popstate"));
                    scrollTo({ top: 0 });
                  }}
                >
                  <Icon size={20} strokeWidth={1.75} aria-hidden="true" />
                  <span>{label}</span>
                  {count(badge) > 0 && <b className="nav-count" aria-label={`${count(badge)} novos`}>{count(badge)}</b>}
                </a>
              ));
            if (!group) return <div className="nav-group top" key={index}>{renderLinks()}</div>;
            return (
              <div className={`nav-group${expanded ? " expanded" : ""}${group === currentGroup ? " has-current" : ""}`} key={group}>
                <button
                  type="button"
                  className="nav-section"
                  aria-expanded={expanded}
                  aria-controls={panelId}
                  onClick={() => setOpenGroup((value) => (value === group ? null : group))}
                >
                  <span className="overline">{group}</span>
                  {!expanded && pending > 0 && <b className="nav-count" aria-label={`${pending} novos`}>{pending}</b>}
                  <ChevronDown size={14} strokeWidth={2.25} aria-hidden="true" />
                </button>
                <div className="nav-panel" id={panelId} inert={!expanded}>
                  <div>{renderLinks()}</div>
                </div>
              </div>
            );
          })}
        </nav>
        <div className="sidebar-foot">
          {profile.role !== "admin" && (
            // Entrada discreta, separada das ferramentas de trabalho.
            <Link to="/sugestoes" className="nav-link nav-quiet" title={collapsed ? "Sugerir melhoria" : undefined} aria-current={isCurrent("/sugestoes") ? "page" : undefined}>
              <Lightbulb size={18} strokeWidth={1.75} aria-hidden="true" />
              <span>Sugerir melhoria</span>
              {counts.suggestions > 0 && <b className="nav-count" aria-label={`${counts.suggestions} com novidade`}>{counts.suggestions}</b>}
            </Link>
          )}
          <Link to="/perfil" className="nav-link user-chip" title={collapsed ? "Meu perfil" : undefined}>
            <span className="avatar sm" aria-hidden="true">{initials(profile.account)}</span>
            <div>
              <strong>{displayName(profile.account)}</strong>
              <RoleBadge role={profile.role} />
            </div>
          </Link>
          <button type="button" className="nav-link" onClick={leave} style={{ border: 0, background: "none", cursor: "pointer", width: "100%" }} title={collapsed ? "Sair" : undefined}>
            <LogOut size={20} strokeWidth={1.75} aria-hidden="true" />
            <span>Sair</span>
          </button>
        </div>
      </aside>
      {open && <div className="scrim" onClick={() => setOpen(false)} aria-hidden="true" />}

      <div className="main">
        <header className={`topbar${scrolled ? " scrolled" : ""}`}>
          <IconButton className="menu-btn" label="Abrir menu" icon={Menu} onClick={() => setOpen(true)} aria-expanded={open} />
          <IconButton className="collapse-btn" label={collapsed ? "Expandir menu" : "Recolher menu"} icon={collapsed ? ChevronsRight : ChevronsLeft} onClick={toggleCollapsed} />
          <div className="crumbs">
            <span className="hide-sm">{profile.role === "admin" ? "Administração do sistema" : profile.role === "diretor" ? "Diretoria financeira" : profile.group}</span>
            <span aria-hidden="true" className="hide-sm">/</span>
            <strong>{title}</strong>
          </div>
          <div className="topbar-actions">
            {profile.role === "admin" ? (
              <Link to="/avisos" className="icon-btn" aria-label={counts.notices ? `Avisos, ${counts.notices} novos` : "Avisos"} title="Avisos">
                <Bell size={20} strokeWidth={1.75} aria-hidden="true" />
                {counts.notices > 0 && <span className="dot" />}
              </Link>
            ) : <AlertsMenu notices={counts.notices} />}
            <Link to="/perfil" className="icon-btn" aria-label="Meu perfil" title="Meu perfil">
              <span className="avatar sm plum" aria-hidden="true">{initials(profile.account)}</span>
            </Link>
          </div>
        </header>

        <main id="conteudo" className="content" tabIndex={-1}>{children}</main>

        <footer className="app-footer">
          <span>Uso interno · Grupo NAAP</span>
          <span>Dados de licitações: <a href="https://pncp.gov.br/app/editais" target="_blank" rel="noopener noreferrer">Portal Nacional de Contratações Públicas</a></span>
          <span>NAAP Monitor 2.0</span>
        </footer>
      </div>

      <nav className="tabbar" aria-label="Atalhos">
        {visible(TABS[profile.role]).map(([href, label, Icon, badge]) => (
          <Link key={href} to={href} aria-current={isCurrent(href) ? "page" : undefined}>
            <Icon size={22} strokeWidth={1.75} aria-hidden="true" />
            {label}
            {count(badge) > 0 && <b className="nav-count">{count(badge)}</b>}
          </Link>
        ))}
        <a href="#menu" onClick={(event) => { event.preventDefault(); setOpen(true); }} aria-expanded={open}>
          <MoreHorizontal size={22} strokeWidth={1.75} aria-hidden="true" />
          Menu
        </a>
      </nav>
    </div>
  );
}
