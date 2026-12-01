//! Offline first-administrator browser assets.

use writ_approval::page::escape;

/// JavaScript to serve at `/bootstrap.js` on the configured approval origin.
pub const SCRIPT: &str = include_str!("browser.js");

/// Required security headers for the bootstrap page and script.
pub const HEADERS: &[(&str, &str)] = &[
    (
        "Content-Security-Policy",
        "default-src 'none'; script-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
    ),
    ("Cache-Control", "no-store"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Content-Type-Options", "nosniff"),
];

pub(super) fn page(origin: &str, options: &str, max_response_bytes: usize) -> String {
    format!(
        r#"<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Register the first administrator’s passkey</title>
<script src="bootstrap.js" defer></script>
</head>
<body>
<main id="bootstrap" data-origin="{}" data-options="{}" data-max-response="{max_response_bytes}">
<h1>Register the first administrator’s passkey</h1>
<button id="register" type="button" disabled>Register passkey</button>
<p id="result" role="status">Checking browser availability.</p>
<section id="response-section" hidden>
<label for="response">Registration response for this maintenance session</label>
<textarea id="response" readonly rows="6" cols="50" spellcheck="false"></textarea>
</section>
</main>
</body>
</html>"#,
        escape(origin),
        escape(options),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn options_stay_in_an_escaped_attribute() {
        let page = page(
            "http://localhost:9487",
            r#"{"label":"<script></script>&\""}"#,
            4096,
        );
        assert!(page.contains(r#"data-origin="http:&#47;&#47;localhost:9487""#));
        assert!(page.contains(
            r#"data-options="{&quot;label&quot;:&quot;&lt;script&gt;&lt;&#47;script&gt;&amp;"#
        ));
        assert!(page.contains(r#"data-max-response="4096""#));
        assert_eq!(page.matches("<script").count(), 1);
        assert!(page.contains(r#"<script src="bootstrap.js" defer></script>"#));
        assert!(page.contains(r#"id="register" type="button" disabled"#));
    }
}
