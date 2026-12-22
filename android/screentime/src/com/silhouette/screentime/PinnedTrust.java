package com.silhouette.screentime;

import android.util.Base64;

import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;

import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/**
 * 只认一张证书：叶子证书公钥（SPKI）的 SHA-256 必须等于 pin。
 * 这样直连 IP 也能防中间人（系统自带的域名校验不适用，靠 pin 代替）。
 */
final class PinnedTrust {
    private static String cachedPin = "";
    private static SSLSocketFactory cachedFactory;

    private PinnedTrust() {}

    static synchronized SSLSocketFactory socketFactory(String pin) throws Exception {
        if (cachedFactory != null && pin.equals(cachedPin)) return cachedFactory;
        final byte[] expected = pin.trim().getBytes("US-ASCII");
        X509TrustManager tm = new X509TrustManager() {
            @Override
            public void checkClientTrusted(X509Certificate[] chain, String authType)
                    throws CertificateException {
                throw new CertificateException("客户端证书不用");
            }

            @Override
            public void checkServerTrusted(X509Certificate[] chain, String authType)
                    throws CertificateException {
                if (chain == null || chain.length == 0) {
                    throw new CertificateException("空证书链");
                }
                try {
                    byte[] spki = chain[0].getPublicKey().getEncoded();
                    String got = Base64.encodeToString(
                            MessageDigest.getInstance("SHA-256").digest(spki), Base64.NO_WRAP);
                    if (!MessageDigest.isEqual(got.getBytes("US-ASCII"), expected)) {
                        throw new CertificateException("证书公钥指纹不匹配");
                    }
                } catch (CertificateException e) {
                    throw e;
                } catch (Exception e) {
                    throw new CertificateException(e);
                }
            }

            @Override
            public X509Certificate[] getAcceptedIssuers() {
                return new X509Certificate[0];
            }
        };
        SSLContext ctx = SSLContext.getInstance("TLS");
        ctx.init(null, new TrustManager[] {tm}, new SecureRandom());
        cachedPin = pin;
        cachedFactory = ctx.getSocketFactory();
        return cachedFactory;
    }
}
