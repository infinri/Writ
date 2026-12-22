"use strict";

(() => {
    const page = document.getElementById("bootstrap");
    const register = document.getElementById("register");
    const result = document.getElementById("result");
    const responseSection = document.getElementById("response-section");
    const response = document.getElementById("response");

    if (window.location.origin !== page.dataset.origin || !window.isSecureContext
            || typeof navigator.credentials?.create !== "function") {
        result.textContent = "Open this page in a supported browser at the configured approval origin.";
        return;
    }

    const decode = (encoded) => Uint8Array.from(
        atob(encoded.replace(/-/g, "+").replace(/_/g, "/")), (char) => char.charCodeAt(0)
    );
    const encode = (buffer) => {
        const bytes = new Uint8Array(buffer);
        let binary = "";
        for (let offset = 0; offset < bytes.length; offset += 4096) {
            binary += String.fromCharCode(...bytes.subarray(offset, offset + 4096));
        }
        return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    };
    let publicKey;
    const maxResponse = Number(page.dataset.maxResponse);
    try {
        publicKey = JSON.parse(page.dataset.options).publicKey;
        publicKey.challenge = decode(publicKey.challenge);
        publicKey.user.id = decode(publicKey.user.id);
        for (const credential of publicKey.excludeCredentials || []) {
            credential.id = decode(credential.id);
        }
        if (!Number.isSafeInteger(maxResponse) || maxResponse <= 0) {
            throw new Error("invalid response bound");
        }
    } catch {
        result.textContent = "The maintenance session supplied invalid registration options.";
        return;
    }

    result.textContent = "Use the authenticator intended for this administrator.";
    register.disabled = false;
    register.addEventListener("click", async () => {
        register.disabled = true;
        result.textContent = "Waiting for the authenticator.";
        try {
            const credential = await navigator.credentials.create({ publicKey });
            if (credential?.type !== "public-key" || !credential.id
                    || !credential.rawId?.byteLength || !credential.response?.attestationObject?.byteLength
                    || !credential.response.clientDataJSON?.byteLength) {
                throw new Error("invalid registration response");
            }
            const rawSize = credential.rawId.byteLength + credential.response.attestationObject.byteLength
                + credential.response.clientDataJSON.byteLength;
            if (rawSize > maxResponse) {
                throw new Error("registration response exceeds its bound");
            }
            const payload = JSON.stringify({
                id: credential.id,
                rawId: encode(credential.rawId),
                type: credential.type,
                extensions: {},
                response: {
                    attestationObject: encode(credential.response.attestationObject),
                    clientDataJSON: encode(credential.response.clientDataJSON),
                },
            });
            if (new TextEncoder().encode(payload).byteLength > maxResponse) {
                throw new Error("registration response exceeds its bound");
            }
            response.value = payload;
            responseSection.hidden = false;
            result.textContent = "Return this response to the maintenance session for verification.";
        } catch {
            result.textContent = "Registration did not complete. Restart the maintenance ceremony.";
        }
    }, { once: true });
})();
