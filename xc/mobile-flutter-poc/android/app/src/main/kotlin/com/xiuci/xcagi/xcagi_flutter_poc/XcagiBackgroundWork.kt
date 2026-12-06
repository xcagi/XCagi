package com.xiuci.xcagi.mobile

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.work.Data
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.time.Instant
import java.util.concurrent.TimeUnit
import org.json.JSONException
import org.json.JSONObject

private const val SessionFileName = "xcagi_session.json"
private const val ClientHeader = "android"
private const val ProductSku = "enterprise"

object XcagiBackgroundWork {
    private const val MobileSyncWork = "xcagi_mobile_sync"
    private const val PushPollWork = "xcagi_push_poll"
    private const val LanProbeWork = "xcagi_lan_probe"

    fun reconcile(
        context: Context,
        loggedIn: Boolean,
        autoSync: Boolean,
        autoLanProbe: Boolean,
        routes: Data,
    ): Map<String, Boolean> {
        val appContext = context.applicationContext
        val wm = WorkManager.getInstance(appContext)
        val constraints =
            Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

        if (!loggedIn) {
            listOf(MobileSyncWork, PushPollWork, LanProbeWork).forEach { wm.cancelUniqueWork(it) }
            return mapOf("mobileSync" to false, "pushPoll" to false, "lanProbe" to false)
        }
        if (autoSync) {
            val req =
                PeriodicWorkRequestBuilder<XcagiMobileSyncWorker>(15, TimeUnit.MINUTES)
                    .setInputData(routes)
                    .setConstraints(constraints)
                    .build()
            wm.enqueueUniquePeriodicWork(
                MobileSyncWork,
                ExistingPeriodicWorkPolicy.UPDATE,
                req,
            )
        } else {
            wm.cancelUniqueWork(MobileSyncWork)
        }

        val pushReq =
            PeriodicWorkRequestBuilder<XcagiPushPollWorker>(15, TimeUnit.MINUTES)
                .setInputData(routes)
                .setConstraints(constraints)
                .build()
        wm.enqueueUniquePeriodicWork(
            PushPollWork,
            ExistingPeriodicWorkPolicy.UPDATE,
            pushReq,
        )

        if (autoLanProbe) {
            val lanReq =
                PeriodicWorkRequestBuilder<XcagiLanProbeWorker>(15, TimeUnit.MINUTES)
                    .setInputData(routes)
                    .build()
            wm.enqueueUniquePeriodicWork(
                LanProbeWork,
                ExistingPeriodicWorkPolicy.UPDATE,
                lanReq,
            )
        } else {
            wm.cancelUniqueWork(LanProbeWork)
        }

        return mapOf(
            "mobileSync" to autoSync,
            "pushPoll" to true,
            "lanProbe" to autoLanProbe,
        )
    }
}

class XcagiMobileSyncWorker(
    context: Context,
    params: WorkerParameters,
) : Worker(context, params) {
    override fun doWork(): Result {
        val session = XcagiWorkerSession.load(applicationContext, inputData) ?: return Result.retry()
        if (!session.autoSync) return Result.success()
        if (session.json.optString("access_token").isBlank()) return Result.success()
        if (session.accessToken.isBlank()) return Result.retry()
        if (session.baseUrl.isBlank()) return Result.retry()

        return try {
            val response =
                XcagiWorkerHttp.postJson(
                    session = session,
                    path = "api/mobile/v1/sync/pull",
                    body = JSONObject().put("since_cursor", session.syncCursor),
                )
            if (!response.optBoolean("success", response.optBoolean("ok", false))) {
                return Result.retry()
            }
            val data = response.optJSONObject("data") ?: JSONObject()
            val scoped = data.optString("cursor_scope") == "account"
            val cursor = data.optLong("cursor", -1)
            if (cursor < 0) return Result.retry()
            val received = session.update {
                put("sync_cursor", if (scoped) cursor else maxOf(session.syncCursor, cursor))
            } ?: return Result.retry()
            if (scoped) {
                val receipt = XcagiWorkerHttp.postJson(
                    received, "api/mobile/v1/sync/ack", JSONObject().put("cursor", cursor),
                )
                if (!receipt.optBoolean("success", receipt.optBoolean("ok", false)) ||
                    (receipt.optJSONObject("data")?.optLong("acked", -1L) ?: -1L) < cursor
                ) return Result.retry()
            }
            received.update {
                put("last_sync_at", Instant.now().toString())
            } ?: return Result.retry()
            Result.success()
        } catch (_: Exception) {
            Result.retry()
        }
    }
}

class XcagiPushPollWorker(
    context: Context,
    params: WorkerParameters,
) : Worker(context, params) {
    override fun doWork(): Result {
        val session = XcagiWorkerSession.load(applicationContext, inputData) ?: return Result.retry()
        if (session.json.optString("access_token").isBlank()) return Result.success()
        if (session.accessToken.isBlank()) return Result.retry()

        return try {
            val response =
                XcagiWorkerHttp.getJson(
                    session = session,
                    // A distinct route fails closed against a pre-ACK host instead of consuming its queue.
                    path = "api/mobile/v1/notifications/pending/ack-required",
                    query = "limit=50",
                )
            if (!response.optBoolean("success", response.optBoolean("ok", false))) {
                return Result.retry()
            }
            val data = response.optJSONObject("data") ?: JSONObject()
            val items = data.optJSONArray("notifications") ?: data.optJSONArray("items")
            if (items != null) {
                for (index in 0 until items.length()) {
                    val row = items.optJSONObject(index) ?: return Result.retry()
                    val id = row.optInt("id", -1)
                    if (id <= 0) return Result.retry()
                    var displayed = false
                    if (!WorkerSessionFile.ifCurrent(session.file, session.raw) {
                            displayed = XcagiNotification.show(applicationContext, row)
                        } || !displayed) return Result.retry()
                    if (!WorkerSessionFile.ifCurrent(session.file, session.raw) {}) return Result.retry()
                    val receipt = XcagiWorkerHttp.postJson(
                        session, "api/mobile/v1/notifications/$id/delivered", JSONObject(),
                    )
                    val delivered = receipt.optJSONObject("data")
                    if (!receipt.optBoolean("success", receipt.optBoolean("ok", false)) ||
                        delivered?.optInt("id", -1) != id ||
                        delivered?.optBoolean("delivered", false) != true
                    ) return Result.retry()
                }
            }
            Result.success()
        } catch (_: Exception) {
            Result.retry()
        }
    }
}

class XcagiLanProbeWorker(
    context: Context,
    params: WorkerParameters,
) : Worker(context, params) {
    override fun doWork(): Result {
        val session = XcagiWorkerSession.load(applicationContext, inputData) ?: return Result.retry()
        if (!session.json.optBoolean("auto_lan_probe") || session.accessToken.isBlank()) return Result.success()
        val probe = inputData.getString("probeRoute").orEmpty().trimEnd('/')
        if (probe.isBlank()) return Result.success()

        val ok =
            runCatching {
                val url = URL("$probe/api/health")
                val connection = (url.openConnection() as HttpURLConnection).apply {
                    instanceFollowRedirects = false
                    connectTimeout = 3_000
                    readTimeout = 3_000
                    requestMethod = "GET"
                }
                try {
                    connection.responseCode in 200..299
                } finally {
                    connection.disconnect()
                }
            }.getOrDefault(false)

        val mode = if (ok) "lan" else "cloud"
        if (session.serverMode != mode) {
            session.update(requireBackground = true) {
                put("server_mode", mode)
                put("sync_cursor", 0)
                put("last_sync_at", "")
            } ?: return Result.retry()
        }
        return Result.success()
    }
}

private data class XcagiWorkerSession(
    val file: File,
    val raw: String,
    val routes: Data,
) {
    val json = JSONObject(raw.ifBlank { "{}" })
    val accessToken: String by lazy { CredentialCipher.decrypt(json.optString("access_token")) }
    val sessionId: String = json.optString("session_id")
    val serverMode: String = json.optString("server_mode").trim().lowercase().ifBlank { "cloud" }
    val autoSync: Boolean = json.optBoolean("auto_sync", true)
    val syncCursor: Long = json.optLong("sync_cursor", 0)
    val baseUrl: String = routes.getString(if (serverMode == "lan") "lanRoute" else "cloudRoute").orEmpty()

    fun update(requireBackground: Boolean = false, change: JSONObject.() -> Unit): XcagiWorkerSession? {
        val next = JSONObject(raw).apply(change).toString()
        return try {
            if (WorkerSessionFile.replace(file, raw, next, requireBackground)) copy(raw = next) else null
        } catch (_: IOException) {
            null
        }
    }

    companion object {
        fun load(context: Context, routes: Data): XcagiWorkerSession? {
            val file = sessionFile(context)
            val session = try {
                val raw = WorkerSessionFile.read(file) ?: return null
                XcagiWorkerSession(file, raw, routes)
            } catch (_: IOException) {
                return null
            } catch (_: JSONException) {
                return null
            }
            // A pending WorkRequest can belong to a previous pairing or an older release.
            if (routes.getString("host") != session.json.optString("fhd_host") ||
                routes.getString("localBase") != session.json.optString("local_base_url") ||
                session.baseUrl.isBlank()
            ) return null
            return session
        }
    }
}

private object XcagiWorkerHttp {
    fun getJson(
        session: XcagiWorkerSession,
        path: String,
        query: String = "",
    ): JSONObject {
        val suffix = if (query.isBlank()) "" else "?$query"
        return requestJson(session, "GET", path, null, suffix)
    }

    fun postJson(
        session: XcagiWorkerSession,
        path: String,
        body: JSONObject,
    ): JSONObject {
        return requestJson(session, "POST", path, body, "")
    }

    private fun requestJson(
        session: XcagiWorkerSession,
        method: String,
        path: String,
        body: JSONObject?,
        suffix: String,
    ): JSONObject {
        val base = session.baseUrl.trimEnd('/')
        val normalizedPath = path.trimStart('/')
        val url = URL("$base/$normalizedPath$suffix")
        val connection = (url.openConnection() as HttpURLConnection).apply {
            instanceFollowRedirects = false
            requestMethod = method
            connectTimeout = 8_000
            readTimeout = 15_000
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Content-Type", "application/json")
            setRequestProperty("X-XCAGI-Client", ClientHeader)
            setRequestProperty("X-XCAGI-SKU", ProductSku)
            if (session.accessToken.isNotBlank()) {
                setRequestProperty("Authorization", "Bearer ${session.accessToken}")
            }
            if (session.sessionId.isNotBlank()) {
                setRequestProperty("X-Session-ID", session.sessionId)
                setRequestProperty("Cookie", "session_id=${session.sessionId}")
            }
            if (body != null) doOutput = true
        }
        try {
            if (body != null) {
                connection.outputStream.use { output ->
                    output.write(body.toString().toByteArray(Charsets.UTF_8))
                }
            }
            val text =
                if (connection.responseCode in 200..299) {
                    connection.inputStream.bufferedReader().readText()
                } else {
                    connection.errorStream?.bufferedReader()?.readText().orEmpty()
                }
            if (connection.responseCode !in 200..299) {
                throw IllegalStateException("HTTP ${connection.responseCode}: $text")
            }
            return JSONObject(text.ifBlank { "{}" })
        } finally {
            connection.disconnect()
        }
    }
}

private object XcagiNotification {
    private const val ChannelId = "xcagi_mobile"

    fun show(context: Context, row: JSONObject): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
                PackageManager.PERMISSION_GRANTED
        ) {
            return false
        }
        val notifications = NotificationManagerCompat.from(context)
        if (!notifications.areNotificationsEnabled()) return false

        val title = row.optString("title").ifBlank { "XCAGI" }
        val body = row.optString("body")
        val route = row.optString("route")
        ensureChannel(context)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            context.getSystemService(NotificationManager::class.java)
                .getNotificationChannel(ChannelId)?.importance == NotificationManager.IMPORTANCE_NONE
        ) return false
        val intent =
            Intent(context, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                if (route.isNotBlank()) putExtra("deep_link_route", route)
            }
        val pending =
            PendingIntent.getActivity(
                context,
                row.optInt("id", route.hashCode()),
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        val notification =
            NotificationCompat.Builder(context, ChannelId)
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(NotificationCompat.BigTextStyle().bigText(body))
                .setContentIntent(pending)
                .setAutoCancel(true)
                .setOnlyAlertOnce(true)
                .build()
        notifications.notify(row.optInt("id"), notification)
        return true
    }

    private fun ensureChannel(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = context.getSystemService(NotificationManager::class.java)
        if (manager.getNotificationChannel(ChannelId) != null) return
        manager.createNotificationChannel(
            NotificationChannel(ChannelId, "XCAGI", NotificationManager.IMPORTANCE_DEFAULT),
        )
    }
}

private fun sessionFile(context: Context): File = File(context.filesDir, SessionFileName)
