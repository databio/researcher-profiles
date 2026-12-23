/**
 * A page's tabs, each one a page at its own address: Sponsus's view switch
 * (`ViewSwitch` in Sponsus's PageHead), a gray strip with the open tab white,
 * centered on its own row above the page. The tabs are links, so each can be
 * opened in a new tab or sent. On a phone, where the row would not fit, it is
 * a dropdown of the same pages: the open tab with a chevron, laid over the
 * device's own select.
 */
import { Link, useNavigate } from "react-router";

export interface PageTab {
  id: string;
  label: string;
  to: string;
  /** Something waiting on the page (suggestions), shown as a small counter above 0. */
  count?: number;
}

export function PageTabs({ tabs, active, label }: { tabs: PageTab[]; active: string; label: string }) {
  const navigate = useNavigate();
  const open = tabs.find((t) => t.id === active);
  return (
    <nav className="page-tabs" aria-label={label}>
      <ul className="page-tabs__list">
        {tabs.map((t) => (
          <li key={t.id}>
            <Link
              to={t.to}
              className={t.id === active ? "page-tabs__tab page-tabs__tab--active" : "page-tabs__tab"}
              aria-current={t.id === active ? "page" : undefined}
            >
              {t.label}
              {(t.count ?? 0) > 0 && <span className="page-tabs__count">{t.count}</span>}
            </Link>
          </li>
        ))}
      </ul>
      <span className="page-tabs__menu">
        <span className="page-tabs__tab page-tabs__tab--active" aria-hidden="true">
          {open?.label}
          <span className="page-tabs__chevron" />
        </span>
        <select
          className="page-tabs__select"
          aria-label={label}
          value={active}
          onChange={(e) => {
            const to = tabs.find((t) => t.id === e.target.value)?.to;
            if (to) navigate(to);
          }}
        >
          {tabs.map((t) => (
            <option key={t.id} value={t.id}>
              {(t.count ?? 0) > 0 ? `${t.label} (${t.count})` : t.label}
            </option>
          ))}
        </select>
      </span>
    </nav>
  );
}
