// Strategy pages take the id as a query parameter, so the whole site can be served as static files
// (GitHub Pages cannot serve a page for every possible /strategy/<id>/...).
const q = (id: string) => encodeURIComponent(id);

export const routes = {
  results: (id: string) => `/strategy/results?id=${q(id)}`,
  edit: (id: string) => `/strategy/edit?id=${q(id)}`,
  portfolio: (id: string) => `/strategy/edit?id=${q(id)}&workspace=portfolio`,
  duplicate: (id: string) => `/strategy/new?from=${q(id)}`,
  /** A strategy handed over by the Import JSON dialog (see `stashImportHandoff`). */
  imported: (handoffId: string) => `/strategy/new?import=${q(handoffId)}`,
  bots: (strategyId?: string) => (strategyId ? `/bots?strategy=${q(strategyId)}` : "/bots"),
  profile: "/profile",
};

/** Old-style /strategy/<id>/results|edit paths, still found in bookmarks. */
export function legacyRoute(pathname: string): string | null {
  const m = /\/strategy\/([0-9a-f-]{36})\/(results|edit)\/?$/i.exec(pathname);
  return m ? routes[m[2] as "results" | "edit"](m[1]) : null;
}
