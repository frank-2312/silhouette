package com.silhouette.screentime;

import android.content.Context;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Calendar;

import javax.net.ssl.HttpsURLConnection;

/** 采一次 → POST 一次 → 把结果写进 Prefs。所有异常就地吞掉，返回一句人话。 */
final class Uploader {
    private Uploader() {}

    static String uploadNow(Context ctx) {
        Prefs p = new Prefs(ctx);
        p.setLastTime(System.currentTimeMillis());
        if (!UsageCollector.hasPermission(ctx)) {
            String msg = "未授权「使用情况访问」，没上传";
            p.setLastStatus(msg);
            return msg;
        }
        StringBuilder summary = new StringBuilder();
        // 0–3 点：先把昨天 0–24 点补全一次。前一天的 23:00 快照只到 23 点，
        // 23:00–24:00 这一段得等过了零点才拿得到；服务端按天覆盖，重发无副作用。
        if (Calendar.getInstance().get(Calendar.HOUR_OF_DAY) <= 3) {
            summary.append(sendOne(p, ctx, "昨天", true)).append("；");
        }
        summary.append(sendOne(p, ctx, "今天", false));
        String msg = summary.toString();
        p.setLastStatus(msg);
        return msg;
    }

    private static String sendOne(Prefs p, Context ctx, String label, boolean yesterday) {
        try {
            JSONObject payload = yesterday
                    ? UsageCollector.collectYesterday(ctx)
                    : UsageCollector.collectToday(ctx);
            Result r = post(p.url(), p.token(), p.pin(), payload.toString());
            boolean ok = r.httpCode >= 200 && r.httpCode < 300;
            return label + (ok ? "已上传 " : "失败 HTTP " + r.httpCode + " ") + r.body;
        } catch (Throwable t) {
            return label + "失败：" + t.getClass().getSimpleName() + " " + String.valueOf(t.getMessage());
        }
    }

    private static final class Result {
        final int httpCode;
        final String body;

        Result(int httpCode, String body) {
            this.httpCode = httpCode;
            this.body = body;
        }
    }

    private static Result post(String url, String token, String pin, String body) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setConnectTimeout(8000);
        conn.setReadTimeout(10000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setInstanceFollowRedirects(false);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        conn.setRequestProperty("Authorization", "Bearer " + token);
        conn.setRequestProperty("User-Agent", "silhouette-screentime/1");
        if (conn instanceof HttpsURLConnection) {
            HttpsURLConnection https = (HttpsURLConnection) conn;
            https.setSSLSocketFactory(PinnedTrust.socketFactory(pin));
            // 身份由证书公钥 pin 保证；连接地址是 IP，主机名校验不适用
            https.setHostnameVerifier(new javax.net.ssl.HostnameVerifier() {
                @Override
                public boolean verify(String hostname, javax.net.ssl.SSLSession session) {
                    return true;
                }
            });
        }
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        conn.setFixedLengthStreamingMode(bytes.length);
        OutputStream out = conn.getOutputStream();
        try {
            out.write(bytes);
            out.flush();
        } finally {
            out.close();
        }
        int code = conn.getResponseCode();
        InputStream in = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
        String text = readAll(in);
        conn.disconnect();
        return new Result(code, text);
    }

    private static String readAll(InputStream in) {
        if (in == null) return "";
        try {
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            byte[] b = new byte[1024];
            int n;
            while ((n = in.read(b)) > 0) {
                buf.write(b, 0, n);
                if (buf.size() > 8192) break;
            }
            in.close();
            return new String(buf.toByteArray(), StandardCharsets.UTF_8);
        } catch (Exception e) {
            return "";
        }
    }
}
