package com.d4a.downloader4all

import android.content.Context
import android.os.Environment
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** The core's Options (core/downloader4all/api.py), as the app stores them. */
data class AppSettings(
    val dest: String = defaultDest(),
    val workers: Int = 3,
    val connections: Int = 4,
    val retries: Int = 5,
    val rateLimitKbps: Int = 0,          // 0 = no limit
    val include: String = "",            // words separated by spaces or commas
    val ignore: String = "",
    val siteFolders: Boolean = true,
    val linkFolders: Boolean = true,
    val password: String = "",
    val gofileToken: String = "",
) {
    /** JSON for d4a_bridge.start(): keys match Options' field names. */
    fun toOptionsJson(): String = JSONObject().apply {
        put("dest", dest)
        put("workers", workers.coerceIn(1, 10))
        put("connections", connections.coerceIn(1, 16))
        put("retries", retries.coerceIn(1, 20))
        put("rate_limit_kbps", if (rateLimitKbps > 0) rateLimitKbps else JSONObject.NULL)
        put("include", JSONArray(words(include)))
        put("ignore", JSONArray(words(ignore)))
        put("site_folders", siteFolders)
        put("link_folders", linkFolders)
        put("password", password.ifBlank { JSONObject.NULL })
        put("gofile_token", gofileToken.ifBlank { JSONObject.NULL })
    }.toString()

    companion object {
        fun defaultDest(): String =
            File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "Downloader4All").path

        private fun words(text: String) = text.split(' ', ',', '\n').map { it.trim() }.filter { it.isNotEmpty() }
    }
}

private val Context.dataStore: DataStore<Preferences> by preferencesDataStore(name = "settings")

object SettingsStore {
    private val DEST = stringPreferencesKey("dest")
    private val WORKERS = intPreferencesKey("workers")
    private val CONNECTIONS = intPreferencesKey("connections")
    private val RETRIES = intPreferencesKey("retries")
    private val RATE = intPreferencesKey("rate_limit_kbps")
    private val INCLUDE = stringPreferencesKey("include")
    private val IGNORE = stringPreferencesKey("ignore")
    private val SITE_FOLDERS = booleanPreferencesKey("site_folders")
    private val LINK_FOLDERS = booleanPreferencesKey("link_folders")
    private val PASSWORD = stringPreferencesKey("password")
    private val GOFILE_TOKEN = stringPreferencesKey("gofile_token")

    fun flow(context: Context): Flow<AppSettings> = context.dataStore.data.map { p ->
        val d = AppSettings()
        AppSettings(
            dest = p[DEST] ?: d.dest,
            workers = p[WORKERS] ?: d.workers,
            connections = p[CONNECTIONS] ?: d.connections,
            retries = p[RETRIES] ?: d.retries,
            rateLimitKbps = p[RATE] ?: d.rateLimitKbps,
            include = p[INCLUDE] ?: d.include,
            ignore = p[IGNORE] ?: d.ignore,
            siteFolders = p[SITE_FOLDERS] ?: d.siteFolders,
            linkFolders = p[LINK_FOLDERS] ?: d.linkFolders,
            password = p[PASSWORD] ?: d.password,
            gofileToken = p[GOFILE_TOKEN] ?: d.gofileToken,
        )
    }

    suspend fun load(context: Context): AppSettings = flow(context).first()

    suspend fun save(context: Context, s: AppSettings) {
        context.dataStore.edit { p ->
            p[DEST] = s.dest
            p[WORKERS] = s.workers
            p[CONNECTIONS] = s.connections
            p[RETRIES] = s.retries
            p[RATE] = s.rateLimitKbps
            p[INCLUDE] = s.include
            p[IGNORE] = s.ignore
            p[SITE_FOLDERS] = s.siteFolders
            p[LINK_FOLDERS] = s.linkFolders
            p[PASSWORD] = s.password
            p[GOFILE_TOKEN] = s.gofileToken
        }
    }
}
