package com.mydive.companion;

import android.util.Base64;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * Mirrors the Python mydive.companion.crypto envelope format:
 * HKDF-SHA256 direction keys + AES-256-GCM with AAD binding the outer header.
 */
public final class CompanionCrypto {
    public static final int PROTOCOL_VERSION = 1;
    public static final int KEY_BYTES = 32;
    public static final int NONCE_BYTES = 12;
    public static final long MAX_CLOCK_SKEW_S = 300;

    private static final byte[] HKDF_SALT = "mydive-companion-v1".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] REQUEST_INFO = "request".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] RESPONSE_INFO = "response".getBytes(StandardCharsets.US_ASCII);
    private static final SecureRandom RANDOM = new SecureRandom();
    private static volatile long clockOffsetMs = 0L;

    private CompanionCrypto() {
    }

    /** Synchronize envelope timestamps with the desktop server clock (from GET /health). */
    public static void setServerTimeSeconds(long serverTimeSeconds) {
        if (serverTimeSeconds <= 0) {
            return;
        }
        clockOffsetMs = serverTimeSeconds * 1000L - System.currentTimeMillis();
    }

    public static long nowSeconds() {
        return (System.currentTimeMillis() + clockOffsetMs) / 1000L;
    }

    public static final class AuthException extends Exception {
        public AuthException(String message) {
            super(message);
        }
    }

    public static String encodeB64u(byte[] data) {
        return Base64.encodeToString(data, Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);
    }

    public static byte[] decodeB64u(String text) throws AuthException {
        if (text == null || text.isEmpty()) {
            throw new AuthException("empty base64url");
        }
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            boolean ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z')
                    || (c >= '0' && c <= '9') || c == '-' || c == '_';
            if (!ok) {
                throw new AuthException("invalid base64url");
            }
        }
        int pad = (4 - (text.length() % 4)) % 4;
        StringBuilder padded = new StringBuilder(text);
        for (int i = 0; i < pad; i++) {
            padded.append('=');
        }
        try {
            return Base64.decode(padded.toString(), Base64.URL_SAFE | Base64.NO_WRAP);
        } catch (IllegalArgumentException exc) {
            throw new AuthException("invalid base64url");
        }
    }

    static byte[] deriveKey(byte[] secret, boolean request) throws Exception {
        if (secret == null || secret.length != KEY_BYTES) {
            throw new AuthException("pairing key must be 32 bytes");
        }
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(HKDF_SALT, "HmacSHA256"));
        byte[] prk = mac.doFinal(secret);
        byte[] info = request ? REQUEST_INFO : RESPONSE_INFO;
        byte[] infoAndOne = Arrays.copyOf(info, info.length + 1);
        infoAndOne[info.length] = 1;
        mac.init(new SecretKeySpec(prk, "HmacSHA256"));
        byte[] okm = mac.doFinal(infoAndOne);
        return Arrays.copyOf(okm, KEY_BYTES);
    }

    private static byte[] aad(String kind, int version, long ts, String nonceText) {
        String value = "mydive-companion|" + kind + "|" + version + "|" + ts + "|" + nonceText;
        return value.getBytes(StandardCharsets.US_ASCII);
    }

    public static JSONObject seal(byte[] secret, JSONObject payload, boolean request) throws Exception {
        long ts = nowSeconds();
        byte[] nonce = new byte[NONCE_BYTES];
        RANDOM.nextBytes(nonce);
        String nonceText = encodeB64u(nonce);
        String kind = request ? "req" : "resp";
        byte[] key = deriveKey(secret, request);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
        cipher.updateAAD(aad(kind, PROTOCOL_VERSION, ts, nonceText));
        byte[] ct = cipher.doFinal(payload.toString().getBytes(StandardCharsets.UTF_8));
        JSONObject envelope = new JSONObject();
        envelope.put("v", PROTOCOL_VERSION);
        envelope.put("ts", ts);
        envelope.put("nonce", nonceText);
        envelope.put("data", encodeB64u(ct));
        return envelope;
    }

    public static JSONObject open(byte[] secret, JSONObject envelope, boolean response) throws Exception {
        if (envelope == null) {
            throw new AuthException("missing envelope");
        }
        int version = envelope.optInt("v", 0);
        long ts = envelope.optLong("ts", 0);
        if (version != PROTOCOL_VERSION) {
            throw new AuthException("unsupported protocol version");
        }
        long now = nowSeconds();
        if (Math.abs(now - ts) > MAX_CLOCK_SKEW_S) {
            throw new AuthException("envelope timestamp outside window");
        }
        String nonceText = envelope.optString("nonce", "");
        byte[] nonce = decodeB64u(nonceText);
        if (nonce.length != NONCE_BYTES) {
            throw new AuthException("invalid nonce");
        }
        byte[] data = decodeB64u(envelope.optString("data", ""));
        if (data.length == 0) {
            throw new AuthException("missing payload");
        }
        String kind = response ? "resp" : "req";
        // deriveKey's boolean means "request"; a response must use the response key.
        byte[] key = deriveKey(secret, !response);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
        cipher.updateAAD(aad(kind, version, ts, nonceText));
        try {
            byte[] plain = cipher.doFinal(data);
            return new JSONObject(new String(plain, StandardCharsets.UTF_8));
        } catch (Exception exc) {
            throw new AuthException("authentication failed");
        }
    }
}
