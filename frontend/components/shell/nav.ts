import {
    LayoutList,
    Film,
    Users,
    Bookmark,
    Settings,
    UserCircle,
    type LucideIcon,
} from "lucide-react";

export interface NavItem {
    href: string;
    /** i18n key (must exist in both locales — wave-C parity enforced). */
    key: string;
    icon: LucideIcon;
}

export const SETTINGS_NAV: NavItem = {
    href: "/set",
    key: "sidebar.settings",
    icon: Settings,
};

export const YOU_NAV: NavItem = {
    href: "/you",
    key: "sidebar.profile",
    icon: UserCircle,
};

// 5-pillar shell navigation: feed · similars · groups · watchlist · you (/you hosts /space + /stats).
// Magic Box stays accessible everywhere via topbar / ⌘K (and mobile center tab).
export const PRIMARY_NAV: NavItem[] = [
    { href: "/feed", key: "sidebar.feed", icon: LayoutList },
    { href: "/mlt", key: "sidebar.more_like_this", icon: Film },
    { href: "/grp", key: "sections.group_vibe", icon: Users },
    { href: "/watch", key: "sidebar.watchlist", icon: Bookmark },
    YOU_NAV,
];

/** Route lookup — never index PRIMARY_NAV positionally. */
const byHref = (href: string): NavItem => {
    const item = PRIMARY_NAV.find((i) => i.href === href);
    if (!item) throw new Error(`nav: no PRIMARY_NAV item for ${href}`);
    return item;
};

/** Mobile bottom-tab subset (handoff: feed · similars · [magic] · groups · you). */
export const MOBILE_TABS: NavItem[] = [byHref("/feed"), byHref("/mlt"), byHref("/grp"), YOU_NAV];

/** Sub-screens where the bottom tab bar is hidden (handoff: back-rows instead). */
export const MOBILE_SUBSCREENS = ["/watch", "/set", "/movie", "/why", "/import"];

export function navLabel(t: (k: string) => string, item: NavItem): string {
    return t(item.key);
}

/**
 * Bottom-tab label. Same key as the sidebar unless the sidebar's name is too
 * long for a fifth of a phone: "More Like This" at 9px overruns its column,
 * where "Clones" used to fit. `mobile.*` already exists for exactly this (see
 * `mobile.magic`).
 */
export function tabLabel(t: (k: string) => string, item: NavItem): string {
    return item.href === "/mlt" ? t("mobile.similars") : navLabel(t, item);
}

/** Active when the pathname is the route or a child of it. */
export function isActive(pathname: string, href: string): boolean {
    return pathname === href || pathname.startsWith(href + "/");
}

/** True on any tab inside the /you hub (Overview, Space map, or Stats). */
export function isYouHubRoute(pathname: string): boolean {
    return isActive(pathname, "/you") || isActive(pathname, "/space") || isActive(pathname, "/stats");
}

/** Nav-item active state where `/you` highlights across the whole /you hub. */
export function isNavItemActive(pathname: string, href: string): boolean {
    return href === "/you" ? isYouHubRoute(pathname) : isActive(pathname, href);
}
