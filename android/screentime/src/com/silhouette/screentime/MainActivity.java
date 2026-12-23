package com.silhouette.screentime;

import android.app.Activity;
import android.app.AlarmManager;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/** 唯一界面：开权限 → 保存 → 立即传一次 → 之后每小时整点自动传。 */
public final class MainActivity extends Activity {
    private Prefs prefs;
    private TextView status;
    private EditText urlInput;
    private EditText tokenInput;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = new Prefs(this);
        setContentView(buildUi());
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (UsageCollector.hasPermission(this)) {
            Scheduler.scheduleNext(this);
            // 系统把后台闹钟压住了的时候，打开 App 顺手补一次最近的账
            if (System.currentTimeMillis() - prefs.lastTime() > 30 * 60 * 1000L) {
                uploadNow();
                return;
            }
        }
        refresh();
    }

    private void refresh() {
        boolean granted = UsageCollector.hasPermission(this);
        boolean exact = Build.VERSION.SDK_INT < 31
                || ((AlarmManager) getSystemService(ALARM_SERVICE)).canScheduleExactAlarms();
        long next = prefs.nextAlarm();
        String nextText = next > 0
                ? new SimpleDateFormat("MM-dd HH:mm", Locale.US).format(new Date(next))
                : "未设置";
        long last = prefs.lastTime();
        String lastText = last > 0
                ? new SimpleDateFormat("MM-dd HH:mm:ss", Locale.US).format(new Date(last))
                        + "  " + prefs.lastStatus()
                : "还没有上传过";
        status.setText("使用情况访问权限：" + (granted ? "已授权" : "未授权")
                + "\n精确闹钟：" + (exact ? "允许" : "未允许（会晚几分钟）")
                + "\n下次上传：" + nextText
                + "\n上次上传：" + lastText);
    }

    private View buildUi() {
        int pad = dp(16);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("屏幕时间上传");
        title.setTextSize(22f);
        root.addView(title);

        status = new TextView(this);
        status.setTextSize(14f);
        status.setPadding(0, dp(8), 0, dp(8));
        root.addView(status);

        root.addView(label("服务器地址"));
        urlInput = new EditText(this);
        urlInput.setSingleLine(true);
        urlInput.setTextSize(13f);
        urlInput.setText(prefs.url());
        root.addView(urlInput);

        root.addView(label("Token"));
        tokenInput = new EditText(this);
        tokenInput.setSingleLine(true);
        tokenInput.setTextSize(13f);
        tokenInput.setText(prefs.token());
        root.addView(tokenInput);

        root.addView(button("① 开启「使用情况访问」权限", new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                try {
                    startActivity(new Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS));
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this,
                            "打不开系统页面，手动去设置里搜「使用情况访问」",
                            Toast.LENGTH_LONG).show();
                }
            }
        }));
        root.addView(button("② 保存并开始（每天 10:00–03:00 每小时）", new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                prefs.save(urlInput.getText().toString(), tokenInput.getText().toString());
                Scheduler.scheduleNext(MainActivity.this);
                refresh();
                uploadNow();
            }
        }));
        root.addView(button("立即上传一次", new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                uploadNow();
            }
        }));
        root.addView(button("允许精确闹钟（可选）", new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                openExactAlarmSettings();
            }
        }));

        TextView note = new TextView(this);
        note.setTextSize(12f);
        note.setPadding(0, dp(12), 0, 0);
        note.setText("上传时段：每天 10:00–03:00，每小时整点一次；每次上传「今天 0 点到现在」的累计。\n"
                + "0–3 点会顺便把昨天 0–24 点补全一次（昨天 23 点后的那段只有过了零点才拿得到）。\n"
                + "权限路径：设置 → 应用设置 → 应用管理 → 屏幕时间上传 → 权限 → 使用情况访问（或设置里直接搜「使用情况访问」）。\n"
                + "HyperOS 还要：应用信息 → 自启动 开、省电策略 无限制，否则可能被杀。");
        root.addView(note);

        ScrollView scroll = new ScrollView(this);
        scroll.addView(root);
        return scroll;
    }

    private void uploadNow() {
        status.setText("上传中…");
        final Context app = getApplicationContext();
        new Thread(new Runnable() {
            @Override
            public void run() {
                final String msg = Uploader.uploadNow(app);
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        refresh();
                        Toast.makeText(MainActivity.this, msg, Toast.LENGTH_LONG).show();
                    }
                });
            }
        }).start();
    }

    private void openExactAlarmSettings() {
        if (Build.VERSION.SDK_INT >= 31) {
            try {
                startActivity(new Intent(
                        Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                        Uri.parse("package:" + getPackageName())));
            } catch (Exception e) {
                Toast.makeText(this, "打不开系统页面：" + e.getMessage(), Toast.LENGTH_SHORT).show();
            }
        } else {
            Toast.makeText(this, "这个系统版本不需要", Toast.LENGTH_SHORT).show();
        }
    }

    private TextView label(String text) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextSize(13f);
        tv.setPadding(0, dp(10), 0, 0);
        return tv;
    }

    private Button button(String text, View.OnClickListener listener) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setOnClickListener(listener);
        return b;
    }

    private int dp(int value) {
        return Math.round(getResources().getDisplayMetrics().density * value);
    }
}
