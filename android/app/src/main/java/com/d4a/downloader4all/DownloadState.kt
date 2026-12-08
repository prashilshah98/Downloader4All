package com.d4a.downloader4all

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

enum class FileStatus { Downloading, Retrying, Done, Skipped, Failed }

data class FileRow(
    val name: String,
    val path: String,
    val done: Long = 0,
    val total: Long? = null,
    val speed: Double = 0.0,
    val status: FileStatus = FileStatus.Downloading,
    val message: String = "",
)

data class LinkRow(
    val url: String,
    val folder: String = "",
    val count: Int? = null,
    val error: String? = null,
    val warnings: List<String> = emptyList(),
    val files: List<FileRow> = emptyList(),
)

data class RunState(
    val running: Boolean = false,
    val links: List<LinkRow> = emptyList(),
    val summary: String? = null,
    val queued: List<String> = emptyList(),   // link texts waiting for the current run
) {
    val active: List<FileRow>
        get() = links.flatMap { it.files }.filter { it.status == FileStatus.Downloading || it.status == FileStatus.Retrying }
    val finishedFiles: Int
        get() = links.sumOf { link -> link.files.count { it.status == FileStatus.Done || it.status == FileStatus.Skipped || it.status == FileStatus.Failed } }
    val totalFiles: Int
        get() = links.sumOf { it.count ?: 0 }
    val speed: Double
        get() = active.sumOf { it.speed }
}

/** Called by Python (d4a_bridge.py) from worker threads for every core Event. */
interface EventListener {
    fun onEvent(kind: String, link: String, file: String, path: String, done: Long, total: Long,
                speed: Double, count: Int, message: String)
}

/** App-wide download state, shared by the service, the notification and the screens. */
object DownloadState : EventListener {
    private val _state = MutableStateFlow(RunState())
    val state: StateFlow<RunState> = _state.asStateFlow()

    /** Text of the links box; survives screen changes and share intents. */
    val draft = MutableStateFlow("")

    fun beginRun() = _state.update { it.copy(running = true, links = emptyList(), summary = null) }

    fun endRun(summary: String) = _state.update { it.copy(running = false, summary = summary) }

    fun enqueue(text: String) = _state.update { it.copy(queued = it.queued + text) }

    fun takeQueued(): String? {
        var next: String? = null
        _state.update { current ->
            next = current.queued.firstOrNull()
            current.copy(queued = current.queued.drop(1))
        }
        return next
    }

    fun clearQueue() = _state.update { it.copy(queued = emptyList()) }

    override fun onEvent(kind: String, link: String, file: String, path: String, done: Long,
                         total: Long, speed: Double, count: Int, message: String) {
        val size = if (total >= 0) total else null
        _state.update { current ->
            when (kind) {
                "link_started" -> current.copy(links = current.links + LinkRow(url = link))
                "link_listed" -> current.withLink(link) { it.copy(count = count, folder = path) }
                "link_failed" -> current.withLink(link) { it.copy(error = message, count = 0) }
                "warning" -> current.withLink(link) { it.copy(warnings = it.warnings + message) }
                "file_started" -> current.withLink(link) {
                    it.copy(files = it.files + FileRow(name = file, path = path, total = size))
                }
                "file_progress" -> current.withFile(link, file, path) {
                    it.copy(done = done, total = size ?: it.total, speed = speed, status = FileStatus.Downloading)
                }
                "file_retry" -> current.withFile(link, file, path) {
                    it.copy(status = FileStatus.Retrying, speed = 0.0, message = message)
                }
                "file_done" -> current.withFile(link, file, path) {
                    it.copy(status = FileStatus.Done, done = done, total = size ?: done, speed = 0.0, message = "")
                }
                "file_skipped" -> current.withFile(link, file, path, add = true) {
                    it.copy(status = FileStatus.Skipped, speed = 0.0, message = message)
                }
                "file_failed" -> current.withFile(link, file, path, add = true) {
                    it.copy(status = FileStatus.Failed, speed = 0.0, message = message)
                }
                else -> current
            }
        }
    }

    private fun RunState.withLink(url: String, change: (LinkRow) -> LinkRow): RunState {
        val index = links.indexOfLast { it.url == url }
        if (index < 0) return this
        return copy(links = links.toMutableList().also { it[index] = change(it[index]) })
    }

    /**
     * Finds a file row by path (or, for failures, which only carry the original name, by
     * name among the unfinished rows); add=true creates the row when it isn't there yet.
     */
    private fun RunState.withFile(url: String, name: String, path: String, add: Boolean = false,
                                  change: (FileRow) -> FileRow): RunState = withLink(url) { link ->
        var index = if (path.isNotEmpty()) link.files.indexOfFirst { it.path == path } else -1
        if (index < 0 && path.isEmpty()) {
            index = link.files.indexOfFirst {
                it.name == name && (it.status == FileStatus.Downloading || it.status == FileStatus.Retrying)
            }
        }
        when {
            index >= 0 -> link.copy(files = link.files.toMutableList().also { it[index] = change(it[index]) })
            add -> link.copy(files = link.files + change(FileRow(name = name, path = path)))
            else -> link
        }
    }
}
