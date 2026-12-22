package com.silhouette.screentime;

import android.content.Context;
import android.content.SharedPreferences;

/** 一个小抽屉：服务器地址 / token / 证书公钥 pin / 上次结果 / 下次闹钟。 */
final class Prefs {
    // 服务器地址和 token 不写死在源码里，首次打开 App 时在界面上手动填写。
    // 直连 IP 时主机名校验不适用，靠证书公钥 pin 鉴权（见 PinnedTrust）。
    static final String DEFAULT_URL = "";
    static final String DEFAULT_TOKEN = "";
    // 服务器证书的 SPKI(SHA-256, base64)。换证书时这里要跟着换（renewal 已开 reuse_key）。
    static final String DEFAULT_PIN = "gNVqm76MPpIF18zY5HrnRiu4PCOHA5uYRw4fPPgvbNQ=";

    private static final String NAME = "screentime";
    private final SharedPreferences sp;

    Prefs(Context ctx) {
        sp = ctx.getApplicationContext().getSharedPreferences(NAME, Context.MODE_PRIVATE);
    }

    String url() {
        String v = sp.getString("url", "");
        return (v == null || v.trim().isEmpty()) ? DEFAULT_URL : v.trim();
    }

    String token() {
        String v = sp.getString("token", "");
        return (v == null || v.trim().isEmpty()) ? DEFAULT_TOKEN : v.trim();
    }

    String pin() {
        String v = sp.getString("pin", "");
        return (v == null || v.trim().isEmpty()) ? DEFAULT_PIN : v.trim();
    }

    void save(String url, String token) {
        sp.edit()
                .putString("url", url == null ? "" : url.trim())
                .putString("token", token == null ? "" : token.trim())
                .apply();
    }

    boolean isConfigured() {
        return !token().isEmpty() && !url().isEmpty();
    }

    long nextAlarm() {
        return sp.getLong("nextAlarm", 0L);
    }

    void setNextAlarm(long value) {
        sp.edit().putLong("nextAlarm", value).apply();
    }

    String lastStatus() {
        return sp.getString("lastStatus", "");
    }

    void setLastStatus(String status) {
        sp.edit().putString("lastStatus", status == null ? "" : status).apply();
    }

    long lastTime() {
        return sp.getLong("lastTime", 0L);
    }

    void setLastTime(long value) {
        sp.edit().putLong("lastTime", value).apply();
    }
}
