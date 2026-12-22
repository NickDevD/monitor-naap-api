import { Suspense, createContext, useCallback, useContext, useEffect, useState } from "react";
import { api, checkSession, onSessionLost } from "./api.js";
import { useRouter } from "./router.jsx";
import Shell from "./components/Shell.jsx";
import Login from "./pages/Login.jsx";
import { BootScreen, PageFallback, lazyPage, prefetchPages } from "./lazyPage.jsx";
import { Empty, Button } from "./components/ui.jsx";

// Cada tela vira um arquivo à parte no build e só é baixada quando a pessoa abre a rota.
// Assim a abertura do sistema carrega apenas o essencial (menu, login e a tela atual).
const Home = lazyPage(() => import("./pages/Home.jsx"));
const AdminOverview = lazyPage(() => import("./pages/Home.jsx"), "AdminOverview");
const Portfolio = lazyPage(() => import("./pages/Portfolio.jsx"));
const Bids = lazyPage(() => import("./pages/Bids.jsx"));
const BidReview = lazyPage(() => import("./pages/BidReview.jsx"));
const Notices = lazyPage(() => import("./pages/Notices.jsx"));
const Requests = lazyPage(() => import("./pages/Requests.jsx"));
const Team = lazyPage(() => import("./pages/Team.jsx"));
const Reports = lazyPage(() => import("./pages/Reports.jsx"));
const Tools = lazyPage(() => import("./pages/Tools.jsx"));
const Balances = lazyPage(() => import("./pages/Balances.jsx"));
const Notes = lazyPage(() => import("./pages/Notes.jsx"));
const Reinf = lazyPage(() => import("./pages/Reinf.jsx"));
const Suggestions = lazyPage(() => import("./pages/Suggestions.jsx"));
const Routines = lazyPage(() => import("./pages/Routines.jsx"));
const People = lazyPage(() => import("./pages/admin/People.jsx"));
const Structure = lazyPage(() => import("./pages/admin/Structure.jsx"));
const GroupMap = lazyPage(() => import("./pages/admin/GroupMap.jsx"));
const Activity = lazyPage(() => import("./pages/admin/Activity.jsx"));
const Administrators = lazyPage(() => import("./pages/admin/Administrators.jsx"));
const AiUsage = lazyPage(() => import("./pages/admin/AiUsage.jsx"));
const Backups = lazyPage(() => import("./pages/admin/Backups.jsx"));
const SuggestionBoard = lazyPage(() => import("./pages/admin/SuggestionBoard.jsx"));
const RoutineStandards = lazyPage(() => import("./pages/admin/RoutineStandards.jsx"));
const Permissions = lazyPage(() => import("./pages/admin/Permissions.jsx"));
const SystemLogs = lazyPage(() => import("./pages/admin/SystemLogs.jsx"));
const BidAgenda = lazyPage(() => import("./pages/BidAgenda.jsx"));
const ClientPanel = lazyPage(() => import("./pages/ClientPanel.jsx"));
const OrgChart = lazyPage(() => import("./pages/OrgChart.jsx"));
const FiscalStatus = lazyPage(() => import("./pages/FiscalStatus.jsx"));
const Profile = lazyPage(() => import("./pages/Profile.jsx"));
const FirstAccess = lazyPage(() => import("./pages/FirstAccess.jsx"));

const ProfileContext = createContext(null);
export const useProfile = () => useContext(ProfileContext);

function roleOf(profile) {
  if (profile.general_admin) return "admin";
  if (profile.profile === "diretor-financeiro") return "diretor";
  return profile.team_lead ? "lider" : "contador";
}

// Funções liberadas para a conta (padrão do perfil + exceções definidas em Gestão > Perfis e permissões).
// A administração geral vê tudo. O servidor confere a mesma regra em cada rota.
export function canUse(profile, feature) {
  return !feature || profile.role === "admin" || Boolean(profile.features?.includes(feature));
}

const MEMBERS = ["lider", "contador", "diretor"];
const EVERYONE = ["admin", ...MEMBERS];

// Rotas da SPA por papel; `feature` exige também a função liberada para a pessoa.
const ROUTES = {
  "/": { title: "Início", element: Home, roles: EVERYONE },
  "/carteira": { title: "Minha carteira", element: Portfolio, roles: ["lider", "contador", "diretor"] },
  "/carteira/cliente": { title: "Painel do cliente", element: ClientPanel, roles: MEMBERS, prefix: true },
  "/diretoria/prazos": { title: "Prazos e contratos", element: BidAgenda, roles: ["diretor"] },
  "/licitacoes": { title: "Licitações", element: Bids, roles: EVERYONE, feature: "consulta-pncp" },
  "/licitacoes/ficha": { title: "Pontos de atenção", element: BidReview, roles: EVERYONE, feature: "consulta-pncp", prefix: true },
  "/avisos": { title: "Avisos", element: Notices, roles: EVERYONE },
  "/solicitacoes": { title: "Solicitações", element: Requests, roles: MEMBERS, feature: "solicitacoes" },
  "/equipe": { title: "Minha equipe", element: Team, roles: ["lider"] },
  "/organograma": { title: "Organograma", element: OrgChart, roles: EVERYONE, feature: "organograma" },
  "/situacao-fiscal": { title: "Situação fiscal", element: FiscalStatus, roles: MEMBERS, feature: "situacao-fiscal" },
  "/relatorios": { title: "Relatórios", element: Reports, roles: ["lider"] },
  "/ferramentas": { title: "Ferramentas", element: Tools, roles: EVERYONE, prefix: true },
  "/balancos": { title: "Análise de balanços", element: Balances, roles: MEMBERS, feature: "analise-balancos", prefix: true },
  "/notas": { title: "Notas explicativas", element: Notes, roles: MEMBERS, feature: "notas-explicativas", prefix: true },
  "/reinf": { title: "Conciliação Reinf", element: Reinf, roles: MEMBERS, feature: "conciliacao-reinf", prefix: true },
  "/gestao/operacao": { title: "Visão da operação", element: AdminOverview, roles: ["admin"] },
  "/gestao/logs": { title: "Logs técnicos", element: SystemLogs, roles: ["admin"] },
  "/gestao/mapa": { title: "Mapa de grupos", element: GroupMap, roles: ["admin"] },
  "/gestao/pessoas": { title: "Pessoas e acessos", element: People, roles: ["admin"] },
  "/gestao/estrutura": { title: "Clientes", element: Structure, roles: ["admin"] },
  "/gestao/atividade": { title: "Atividade das equipes", element: Activity, roles: ["admin"] },
  "/gestao/administradores": { title: "Administradores", element: Administrators, roles: ["admin"] },
  "/gestao/backup": { title: "Backup e restauração", element: Backups, roles: ["admin"] },
  "/gestao/ia": { title: "Consumo de IA", element: AiUsage, roles: ["admin"] },
  "/gestao/sugestoes": { title: "Sugestões", element: SuggestionBoard, roles: ["admin"] },
  "/gestao/rotinas": { title: "Procedimentos padrão", element: RoutineStandards, roles: ["admin"] },
  "/gestao/permissoes": { title: "Perfis e permissões", element: Permissions, roles: ["admin"] },
  "/rotinas": { title: "Rotinas e POPs", element: Routines, roles: MEMBERS, feature: "rotinas" },
  "/sugestoes": { title: "Sugestões", element: Suggestions, roles: MEMBERS },
  "/perfil": { title: "Meu perfil", element: Profile, roles: EVERYONE },
};

// Endereços da versão anterior continuam funcionando.
const LEGACY = {
  "/gestao": "/", "/perfil/licitacoes": "/licitacoes", "/perfil/equipe": "/equipe",
  "/minhas-carteiras": "/carteira", "/entrar": "/",
};

export function matchRoute(path) {
  if (ROUTES[path]) return ROUTES[path];
  const prefix = Object.keys(ROUTES).find((key) => ROUTES[key].prefix && path.startsWith(key + "/"));
  return prefix ? ROUTES[prefix] : null;
}

export default function App() {
  const { path, navigate } = useRouter();
  const [state, setState] = useState({ status: "loading", profile: null });

  const loadProfile = useCallback(async () => {
    if (!(await checkSession())) {
      setState({ status: "signed-out", profile: null });
      return;
    }
    try {
      const profile = await api("/api/minhas-carteiras");
      setState({ status: "ready", profile: { ...profile, role: roleOf(profile) } });
    } catch {
      setState({ status: "signed-out", profile: null });
    }
  }, []);

  useEffect(() => { loadProfile(); }, [loadProfile]);
  useEffect(() => onSessionLost(() => setState({ status: "signed-out", profile: null })), []);
  useEffect(() => {
    if (LEGACY[path]) navigate(LEGACY[path], { replace: true });
  }, [path, navigate]);

  // Depois que a tela atual abre, as demais telas liberadas para a pessoa são baixadas em segundo plano,
  // para a navegação seguir instantânea.
  useEffect(() => {
    const { profile } = state;
    if (state.status !== "ready" || profile.must_change_password) return undefined;
    return prefetchPages(Object.values(ROUTES)
      .filter((item) => item.roles.includes(profile.role) && canUse(profile, item.feature))
      .map((item) => item.element));
  }, [state]);

  if (state.status === "loading") return <BootScreen />;
  if (state.status === "signed-out") {
    return <Login onSignedIn={loadProfile} />;
  }

  const { profile } = state;
  if (profile.must_change_password) {
    return (
      <Suspense fallback={<BootScreen />}>
        <FirstAccess profile={profile} onDone={loadProfile} />
      </Suspense>
    );
  }
  const route = matchRoute(path);
  const allowed = route && route.roles.includes(profile.role) && canUse(profile, route.feature);
  const Page = allowed ? route.element : null;

  return (
    <ProfileContext.Provider value={{ ...profile, reload: loadProfile }}>
      <Shell title={allowed ? route.title : route ? "Acesso restrito" : "Página não encontrada"}>
        {Page ? <Suspense key={path} fallback={<PageFallback />}><Page /></Suspense> : (
          <div className="card">
            <Empty
              title={!route ? "Página não encontrada" : route.roles.includes(profile.role) ? "Esta função não está liberada para você" : "Esta área não faz parte do seu perfil"}
              action={<Button variant="primary" onClick={() => navigate("/")}>Voltar ao início</Button>}
            >
              {route ? "Peça à administração caso precise deste acesso." : "O endereço pode ter mudado na nova versão do NAAP Monitor."}
            </Empty>
          </div>
        )}
      </Shell>
    </ProfileContext.Provider>
  );
}
