/** Shared Clerk ACID brutalist appearance for ClerkProvider (global UserButton/UserProfile)
 * and /login /register auth views. Kept in a plain TS module so Server Components
 * (`app/layout.tsx`) can import it directly without pulling client bundles.
 */
export const clerkAcidAppearance = {
    options: {
        socialButtonsVariant: "blockButton" as const,
        socialButtonsPlacement: "top" as const,
        showOptionalFields: false,
    },
    variables: {
        borderRadius: "0px",
        fontFamily: "'IBM Plex Mono', monospace",
        colorPrimary: "#f7e800",
        colorText: "#eeeeee",
        colorTextOnPrimaryBackground: "#050505",
        colorTextSecondary: "#b0b0b0",
        colorNeutral: "#e5e5e5",
        colorBackground: "#050505",
        colorInputText: "#eeeeee",
        colorInputBackground: "#111111",
        colorDanger: "#ff5c5c",
    },
    elements: {
        rootBox: "font-mono w-full",
        cardBox: "w-full shadow-none",
        card: "bg-transparent border-0 rounded-none shadow-none p-0 gap-4",
        header: { display: "none" },
        socialButtonsBlockButton:
            "rounded-none border border-border-2 bg-bg-2 font-mono !text-fg shadow-none hover:border-primary hover:bg-bg-3 focus-visible:!outline focus-visible:!outline-2 focus-visible:!outline-offset-2 focus-visible:!outline-primary",
        socialButtonsBlockButtonText: "font-mono !text-fg",
        dividerLine: "bg-border-2",
        dividerText: "font-mono text-[11px] uppercase tracking-widest !text-fg-2",
        formFieldLabel: "font-mono text-[11px] uppercase tracking-wide !text-fg-2",
        formFieldInput:
            "rounded-none bg-bg-3 border border-border-2 font-mono !text-fg shadow-none focus:border-primary",
        formFieldInputShowPasswordButton: "!text-fg-2 hover:!text-primary",
        formFieldAction: "font-mono !text-primary hover:underline",
        formButtonPrimary:
            "rounded-none border border-primary bg-primary !text-primary-ink font-display font-bold uppercase tracking-widest shadow-none hover:bg-transparent hover:!text-primary focus-visible:!outline focus-visible:!outline-2 focus-visible:!outline-offset-2 focus-visible:!outline-primary",
        footer: "bg-transparent",
        footerActionText: "font-mono !text-fg-2",
        footerActionLink: "font-mono !text-primary hover:underline",
        identityPreviewText: "font-mono !text-fg",
        identityPreviewEditButton: "!text-primary",
        formResendCodeLink: "!text-primary",
        otpCodeFieldInput: "rounded-none border-border-2 bg-bg-3 font-mono !text-fg",
        alert: "rounded-none border border-danger bg-bg-2",
        alertText: "font-mono !text-fg",
        // Global <UserButton /> & <UserProfile /> ACID brutalist skins
        userButtonPopoverCard: "rounded-none border border-border-2 bg-bg-2 font-mono shadow-none",
        userButtonPopoverActionButton: "rounded-none font-mono !text-fg hover:bg-bg-3 hover:!text-primary",
        userButtonPopoverActionButtonText: "font-mono text-xs !text-fg",
        userButtonPopoverFooter: "hidden",
        modalContent: "rounded-none border border-border-2 bg-bg font-mono shadow-none",
        navbar: "border-r border-border-2 bg-bg-2 font-mono",
        navbarButton: "rounded-none font-mono text-xs !text-fg-2 hover:!text-primary",
        pageScrollBox: "bg-bg font-mono",
        badge: "rounded-none border border-primary/40 bg-primary/10 font-mono text-[11px] uppercase !text-primary",
        tagInputContainer: "rounded-none border border-border-2 bg-bg-3 font-mono",
    },
};
