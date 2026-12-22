import { esES } from "@clerk/localizations/es-ES";

// Server-side only (root layout). The panels this app never opens are half of what every page would carry.
const { userProfile, organizationProfile, billing, configureSSO, ...used } = esES;

const CHECK_EMAIL = "Revisa tu correo electrónico";

/** Clerk's Spanish switches between "usted" and "tú"; the app always says "tú". */
export const clerkSpanish = {
    ...used,
    formFieldInputPlaceholder__emailAddress: "Escribe tu correo electrónico",
    formFieldInputPlaceholder__emailAddress_username: "Escribe tu correo o nombre de usuario",
    formFieldInputPlaceholder__password: "Escribe tu contraseña",
    formFieldInputPlaceholder__username: "Escribe tu nombre de usuario",
    signIn: {
        ...used.signIn,
        start: { ...used.signIn?.start, actionLink: "Regístrate" },
        password: { ...used.signIn?.password, title: "Escribe tu contraseña" },
        emailCode: { ...used.signIn?.emailCode, title: CHECK_EMAIL },
        emailCodeMfa: { ...used.signIn?.emailCodeMfa, title: CHECK_EMAIL, formTitle: CHECK_EMAIL },
        passkey: { ...used.signIn?.passkey, subtitle: "Usa tu clave de acceso para continuar." },
        resetPassword: { ...used.signIn?.resetPassword, requiredMessage: "Por seguridad, tienes que cambiar tu contraseña." },
        alternativeMethods: {
            ...used.signIn?.alternativeMethods,
            getHelp: {
                ...used.signIn?.alternativeMethods?.getHelp,
                content: "Si no consigues entrar en tu cuenta, escríbenos y te ayudaremos a recuperar el acceso lo antes posible.",
            },
        },
    },
    signUp: {
        ...used.signUp,
        continue: { ...used.signUp?.continue, title: "Rellena los campos que faltan", actionText: "¿Ya tienes una cuenta?" },
        emailCode: {
            ...used.signUp?.emailCode,
            title: "Verifica tu correo electrónico",
            formSubtitle: "Escribe el código de verificación que te hemos enviado por correo",
        },
    },
};
