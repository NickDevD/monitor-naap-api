import { lazy } from "react";
import { Button, Empty, LoadingCard, Skeleton } from "./components/ui.jsx";

// Carregamento das telas sob demanda (React.lazy): cada página vira um arquivo à parte no build.
const RELOAD_KEY = "naap:telas-recarregadas";

// Depois de uma atualização do sistema, a aba aberta pode pedir um arquivo de tela que já não existe.
// Recarrega a página uma vez para buscar a versão nova; se falhar de novo, mostra o aviso na própria tela.
function recover() {
  const last = Number(sessionStorage.getItem(RELOAD_KEY) || 0);
  if (Date.now() - last > 30_000) {
    sessionStorage.setItem(RELOAD_KEY, String(Date.now()));
    location.reload();
    return new Promise(() => {});
  }
  return { default: LoadFailed };
}

export function lazyPage(load, name = "default") {
  let pending;
  let loaded;
  const fetchModule = () => (pending ??= load().then((module) => (loaded = module), (error) => {
    pending = undefined;
    throw error;
  }));
  // Tela já baixada em segundo plano: entrega na hora (thenable síncrono), sem passar pelo esqueleto.
  const Page = lazy(() => (loaded
    ? { then: (resolve) => resolve({ default: loaded[name] }) }
    : fetchModule().then((module) => ({ default: module[name] }), recover)));
  Page.preload = () => fetchModule().catch(() => {});
  return Page;
}

// Baixa as telas em segundo plano, uma por vez, quando o navegador estiver ocioso. Devolve a função que cancela.
export function prefetchPages(pages) {
  const queue = [...new Set(pages)].filter((page) => page?.preload);
  const connection = navigator.connection;
  if (!queue.length || connection?.saveData || /(^|-)2g$/.test(connection?.effectiveType ?? "")) return undefined;
  const idle = window.requestIdleCallback ?? ((callback) => setTimeout(callback, 200));
  const cancelIdle = window.cancelIdleCallback ?? clearTimeout;
  let handle;
  let stopped = false;
  const next = () => {
    const page = queue.shift();
    if (stopped || !page) return;
    page.preload().then(() => { if (!stopped) handle = idle(next); });
  };
  const start = setTimeout(() => { handle = idle(next); }, 1500);
  return () => {
    stopped = true;
    clearTimeout(start);
    if (handle !== undefined) cancelIdle(handle);
  };
}

// Esqueleto exibido enquanto a tela é baixada; só aparece se a espera passar de um instante (sem piscar).
export function PageFallback() {
  return (
    <div className="page-fallback stack" aria-busy="true" role="status">
      <span className="sr-only">Carregando a tela…</span>
      <div className="page-fallback-metrics" aria-hidden="true">
        {[0, 1, 2].map((index) => (
          <div key={index} className="card stack"><Skeleton height={12} width="45%" /><Skeleton height={26} width="60%" /></div>
        ))}
      </div>
      <div className="grid grid-main">
        <LoadingCard lines={5} />
        <LoadingCard lines={3} />
      </div>
    </div>
  );
}

// Tela de abertura enquanto a sessão é conferida.
export function BootScreen() {
  return <div className="login-form" style={{ minHeight: "100dvh" }} aria-busy="true"><span className="spinner" /></div>;
}

function LoadFailed() {
  return (
    <div className="card">
      <Empty
        title="Não foi possível abrir esta tela"
        action={<Button variant="primary" onClick={() => location.reload()}>Recarregar a página</Button>}
      >
        A conexão pode ter caído ou o sistema acabou de ser atualizado.
      </Empty>
    </div>
  );
}
