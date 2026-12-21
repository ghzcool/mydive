package com.mydive.companion;

import org.json.JSONObject;

import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/** Parsed MyDive pairing profile (desktop id/name, HTTPS URL and 256-bit key). */
public final class PairingProfile {
    private static final Pattern ID_PATTERN = Pattern.compile("^[A-Za-z0-9_-]{4,64}$");
    private static final Pattern KEY_PATTERN = Pattern.compile("^[A-Za-z0-9_-]{43}$");

    public final String desktopId;
    public final String name;
    public final String url;
    public final byte[] key;
    public final String mode;

    public PairingProfile(String desktopId, String name, String url, byte[] key, String mode) {
        this.desktopId = desktopId;
        this.name = name;
        this.url = url;
        this.key = key;
        this.mode = mode;
    }

    public static PairingProfile parseUri(String raw) throws Exception {
        String input = raw == null ? "" : raw.trim();
        URI uri;
        try {
            uri = new URI(input);
        } catch (Exception exc) {
            throw new IllegalArgumentException("invalid URI");
        }
        if (uri.getScheme() == null || !"mydive".equalsIgnoreCase(uri.getScheme())
                || uri.getHost() == null || !"pair".equalsIgnoreCase(uri.getHost())) {
            throw new IllegalArgumentException("not a MyDive pairing QR");
        }
        Map<String, String> query = parseQuery(uri.getRawQuery());
        int version;
        try {
            version = Integer.parseInt(query.getOrDefault("v", "0"));
        } catch (NumberFormatException exc) {
            throw new IllegalArgumentException("invalid pairing version");
        }
        if (version != 1) {
            throw new IllegalArgumentException("unsupported pairing version");
        }
        String desktopId = query.getOrDefault("id", "").trim();
        if (!ID_PATTERN.matcher(desktopId).matches()) {
            throw new IllegalArgumentException("invalid desktop id");
        }
        String mode = query.getOrDefault("mode", "cloudflare").trim().toLowerCase(Locale.ROOT);
        if (mode.isEmpty()) {
            mode = "cloudflare";
        }
        if (mode.length() > 24) {
            mode = mode.substring(0, 24);
        }
        String url = validateUrl(query.getOrDefault("url", ""), mode);
        String keyText = query.getOrDefault("key", "");
        if (!KEY_PATTERN.matcher(keyText).matches()) {
            throw new IllegalArgumentException("invalid pairing key");
        }
        byte[] key = CompanionCrypto.decodeB64u(keyText);
        if (key.length != CompanionCrypto.KEY_BYTES) {
            throw new IllegalArgumentException("invalid pairing key length");
        }
        String name = query.getOrDefault("name", "MyDive").replaceAll("\\s+", " ").trim();
        if (name.isEmpty()) {
            name = "MyDive";
        }
        if (name.length() > 80) {
            name = name.substring(0, 80);
        }
        return new PairingProfile(desktopId, name, url, key, mode);
    }

    private static Map<String, String> parseQuery(String rawQuery) throws Exception {
        Map<String, String> result = new HashMap<>();
        if (rawQuery == null || rawQuery.isEmpty()) {
            return result;
        }
        for (String pair : rawQuery.split("&")) {
            if (pair.isEmpty()) {
                continue;
            }
            String[] parts = pair.split("=", 2);
            String key = URLDecoder.decode(parts[0], "UTF-8");
            String value = parts.length > 1 ? URLDecoder.decode(parts[1], "UTF-8") : "";
            result.put(key, value);
        }
        return result;
    }

    private static String validateUrl(String raw, String mode) {
        String value = raw == null ? "" : raw.trim();
        while (value.endsWith("/")) {
            value = value.substring(0, value.length() - 1);
        }
        URI uri;
        try {
            uri = new URI(value);
        } catch (Exception exc) {
            throw new IllegalArgumentException("invalid pairing URL");
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        if (!"https".equals(scheme) && !"http".equals(scheme)) {
            throw new IllegalArgumentException("pairing URL must be http(s)");
        }
        if (uri.getHost() == null || uri.getHost().isEmpty()) {
            throw new IllegalArgumentException("pairing URL missing host");
        }
        if (uri.getRawUserInfo() != null) {
            throw new IllegalArgumentException("pairing URL must not contain credentials");
        }
        if (uri.getRawFragment() != null) {
            throw new IllegalArgumentException("pairing URL must not contain a fragment");
        }
        if (!"https".equals(scheme)) {
            String host = uri.getHost().toLowerCase(Locale.ROOT);
            boolean loopback = "localhost".equals(host) || "127.0.0.1".equals(host) || "::1".equals(host);
            if (!("local".equals(mode) && loopback)) {
                throw new IllegalArgumentException("remote pairing URL must use HTTPS");
            }
        }
        return value;
    }

    public JSONObject toJson() throws Exception {
        JSONObject obj = new JSONObject();
        obj.put("desktop_id", desktopId);
        obj.put("name", name);
        obj.put("url", url);
        obj.put("key", CompanionCrypto.encodeB64u(key));
        obj.put("mode", mode);
        return obj;
    }

    public static PairingProfile fromJson(String json) throws Exception {
        JSONObject obj = new JSONObject(json);
        byte[] key = CompanionCrypto.decodeB64u(obj.getString("key"));
        if (key.length != CompanionCrypto.KEY_BYTES) {
            throw new IllegalArgumentException("invalid stored key");
        }
        String url = validateUrl(obj.getString("url"), obj.optString("mode", "cloudflare"));
        String id = obj.getString("desktop_id");
        if (!ID_PATTERN.matcher(id).matches()) {
            throw new IllegalArgumentException("invalid stored desktop id");
        }
        return new PairingProfile(
                id,
                obj.optString("name", "MyDive"),
                url,
                key,
                obj.optString("mode", "cloudflare")
        );
    }
}
