package com.silhouette.screentime;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 重启 / 装新包 / 改时间以后，把下一次整点闹钟重新排上。 */
public final class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        Context app = context.getApplicationContext();
        if (new Prefs(app).isConfigured()) {
            Scheduler.scheduleNext(app);
        }
    }
}
