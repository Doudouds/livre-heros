package fr.portesimaginaire.remote

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.media.MediaPlayer
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.View
import android.view.WindowInsets
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.Future

class StoryAdminActivity : Activity() {
    private val green = Color.rgb(36, 79, 73)
    private val paper = Color.rgb(246, 242, 233)
    private val ink = Color.rgb(40, 61, 56)
    private val surface = Color.rgb(255, 252, 246)
    private val handler = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()
    private val playbackExecutor = Executors.newSingleThreadExecutor()
    private val prefs by lazy { getSharedPreferences("story_admin", MODE_PRIVATE) }
    private lateinit var body: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var notice: TextView
    private lateinit var audioNotice: TextView
    private lateinit var audioControl: Button
    private var endpoint: AdminEndpoint? = null
    private var settings = true
    private var running = false
    private var foreground = false
    private var online = false
    private var status = JSONObject()
    private var inventory = JSONObject()
    private var book = ""
    private var mode = "interactive"
    private var showTask = false
    private var player: MediaPlayer? = null
    private var playbackFile: File? = null
    private var playbackTask: Future<*>? = null
    private var playbackRequest = 0L
    private val poll = object : Runnable {
        override fun run() {
            if (foreground && !settings && !running) refresh()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        endpoint = runCatching {
            AdminEndpoint(prefs.getString("host", "").orEmpty(), prefs.getInt("port", 22),
                prefs.getString("user", "").orEmpty(), prefs.getString("fingerprint", "").orEmpty())
        }.getOrNull()
        settings = endpoint == null
        book = savedInstanceState?.getString("book") ?: prefs.getString("book", "").orEmpty()
        mode = savedInstanceState?.getString("mode") ?: prefs.getString("mode", "interactive").orEmpty()
        showTask = savedInstanceState?.getBoolean("showTask") ?: false
        val root = column().apply { setBackgroundColor(paper) }
        val header = LinearLayout(this).apply { setPadding(dp(16), dp(8), dp(16), dp(5)) }
        header.addView(button("Retour") { finish() })
        header.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
        header.addView(button("Connexion SSH") {
            if (!running) {
                stopListening()
                settings = true
                render()
            }
        })
        root.addView(header)
        notice = label("", 14).apply {
            setPadding(dp(20), dp(4), dp(20), dp(4))
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            visibility = View.GONE
        }
        root.addView(notice)
        val audioBar = LinearLayout(this).apply { setPadding(dp(20), 0, dp(16), 0) }
        audioNotice = label("", 14).apply {
            accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
            visibility = View.GONE
        }
        audioBar.addView(audioNotice, LinearLayout.LayoutParams(0, -2, 1f))
        audioControl = button("Arrêter l’écoute") { stopListening() }.apply { visibility = View.GONE }
        audioBar.addView(audioControl)
        root.addView(audioBar)
        scroll = ScrollView(this).apply { isFillViewport = true }
        body = column().apply { setPadding(dp(20), dp(12), dp(20), dp(24)) }
        scroll.addView(body)
        root.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        root.setOnApplyWindowInsetsListener { view, insets ->
            if (Build.VERSION.SDK_INT >= 30) {
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.ime())
                view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            } else {
                @Suppress("DEPRECATION")
                view.setPadding(insets.systemWindowInsetLeft, insets.systemWindowInsetTop,
                    insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
            }
            insets
        }
        setContentView(root)
        render()
    }

    override fun onStart() {
        super.onStart()
        foreground = true
        if (!settings) refresh(true)
    }

    override fun onStop() {
        foreground = false
        handler.removeCallbacks(poll)
        stopListening()
        super.onStop()
    }

    override fun onDestroy() {
        executor.shutdownNow()
        playbackExecutor.shutdownNow()
        super.onDestroy()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        outState.putString("book", book)
        outState.putString("mode", mode)
        outState.putBoolean("showTask", showTask)
        super.onSaveInstanceState(outState)
    }

    private fun render(resetScroll: Boolean = false) {
        val offset = if (resetScroll) 0 else scroll.scrollY
        body.removeAllViews()
        body.addView(label("Administration des contes", 29, heading = true))
        if (settings) connectionForm() else dashboard()
        scroll.post { scroll.scrollTo(0, offset) }
    }

    private fun connectionForm() {
        val target = endpoint
        val fields = card(body)
        val host = field(fields, "Adresse du PC fixe", target?.host.orEmpty())
        val port = field(fields, "Port SSH", (target?.port ?: 22).toString(), InputType.TYPE_CLASS_NUMBER)
        val user = field(fields, "Compte SSH", target?.user.orEmpty())
        val fingerprint = field(fields, "Empreinte RSA du PC (SHA256)", target?.fingerprint.orEmpty())
        fields.addView(button("Copier la clé publique du téléphone") {
            work("Préparation de la clé…", AdminSsh::publicKey) { publicKey ->
                getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Clé SSH publique", publicKey))
                showNotice("Clé publique copiée. Ajoute-la au compte SSH du PC fixe, puis connecte-toi.")
            }
        })
        fields.addView(button("Connecter", primary = true) {
            val candidate = runCatching {
                AdminEndpoint(host.text.toString().trim().removeSurrounding("[", "]"),
                    port.text.toString().toIntOrNull() ?: 0, user.text.toString().trim(),
                    fingerprint.text.toString().trim())
            }.getOrElse { showNotice(it.message.orEmpty()); return@button }
            work("Connexion au PC fixe…", { fetch(candidate, "", mode, null, true) }) { snapshot ->
                endpoint = candidate
                prefs.edit().putString("host", candidate.host).putInt("port", candidate.port)
                    .putString("user", candidate.user).putString("fingerprint", candidate.fingerprint).apply()
                settings = false
                applySnapshot(snapshot, true)
            }
        })
        if (target != null) fields.addView(button("Revenir au suivi") {
            if (!running) { settings = false; render(true); refresh(true) }
        })
    }

    private fun dashboard() {
        val job = status.optJSONObject("job") ?: JSONObject()
        val books = status.optJSONArray("books").objects()
        val busy = status.optBoolean("busy")
        val pending = status.optBoolean("shutdown_pending")
        val writable = online && !busy && !pending
        if (books.isEmpty()) {
            taskPanel(card(body), books, job, writable, busy, pending)
            return
        }
        val catalog = card(body)
        val title = books.firstOrNull { it.optString("id") == book }?.optString("title") ?: "Choisir un conte"
        catalog.addView(button(title, enabled = online) {
            choose("Conte", books.map { it.optString("title") }) { index ->
                book = books[index].optString("id")
                inventory = JSONObject()
                render(true)
                refresh(true)
            }
        })
        val modes = inventory.optJSONObject("modes")
        val tabs = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        for ((key, name) in listOf("interactive" to "Jeu interactif", "automatic" to "Écoute automatique")) {
            val summary = modes?.optJSONObject(key)
            val caption = if (summary == null) name else "$name\n${summary.optInt("ready")}/${summary.optInt("total")} prêts"
            tabs.addView(button(caption, primary = mode == key, enabled = online) {
                if (!running && key != mode) {
                    mode = key
                    inventory = JSONObject()
                    render(true)
                    refresh(true)
                }
            }, LinearLayout.LayoutParams(0, -2, 1f).apply { topMargin = dp(6); rightMargin = dp(4) })
        }
        catalog.addView(tabs)
        if (inventory.has("approved")) generationActions(catalog, modes, writable)

        val taskLabel = if (job.optString("status") == "running") "Génération en cours · afficher le suivi"
            else "Suivi des tâches et extinction du PC"
        catalog.addView(button(if (showTask) "Masquer le suivi des tâches" else taskLabel) {
            showTask = !showTask
            render()
        })
        catalog.addView(button("Actualiser", enabled = !running) { refresh(true) })
        if (showTask) taskPanel(card(body), books, job, writable, busy, pending)

        val rows = inventory.optJSONArray("rows").objects()
        if (rows.isEmpty()) return
        val list = card(body)
        list.addView(label("Segments audio", 20, heading = true))
        for (row in rows) {
            val id = row.getString("id")
            val item = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            item.addView(button(rowLabel(row)) { segmentDetails(row, writable) }.apply {
                gravity = android.view.Gravity.START or android.view.Gravity.CENTER_VERTICAL
            }, LinearLayout.LayoutParams(0, -2, 1f).apply { topMargin = dp(4); rightMargin = dp(6) })
            if (row.optString("status") == "ready") {
                item.addView(button("Écouter") { listen(id) }.apply {
                    contentDescription = "Écouter · ${rowLabel(row)}"
                })
            }
            list.addView(item)
        }
    }

    private fun generationActions(catalog: LinearLayout, modes: JSONObject?, writable: Boolean) {
        val firstGame = modes?.optJSONObject("interactive")?.optJSONObject("first")
        val firstAuto = modes?.optJSONObject("automatic")?.optJSONObject("first")
        if (!inventory.optBoolean("approved")) {
            val gameReady = firstGame?.optString("status") == "ready"
            val autoReady = firstAuto?.optString("status") == "ready"
            if (gameReady && autoReady) {
                catalog.addView(label("Les deux débuts sont prêts à écouter avant validation.", 14))
            } else {
                catalog.addView(button("Générer les débuts manquants", enabled = writable) {
                    command(request("generate").put("target", "first"))
                })
            }
            if (gameReady) catalog.addView(button("Écouter le début du jeu") {
                firstGame?.let { listen(it.getString("id"), "interactive") }
            })
            if (autoReady) catalog.addView(button("Écouter le début automatique") {
                firstAuto?.let { listen(it.getString("id"), "automatic") }
            })
            if (modes == null || (gameReady && autoReady)) {
                catalog.addView(button("Valider les deux débuts écoutés", enabled = writable) {
                    confirm("Valider les deux débuts ?", "Valide après avoir écouté le début de chaque mode.", "Valider") {
                        command(request("approve"))
                    }
                })
            }
            return
        }
        val remaining = modes?.let { summaries ->
            listOf("interactive", "automatic").sumOf { key ->
                val summary = summaries.getJSONObject(key)
                summary.getInt("total") - summary.getInt("ready")
            }
        }
        if (remaining == 0) {
            catalog.addView(label("Les deux versions sont complètes.", 14))
        } else {
            val title = when (remaining) {
                null -> "Compléter les deux versions"
                1 -> "Compléter 1 audio"
                else -> "Compléter $remaining audios"
            }
            catalog.addView(button(title, true, writable) { command(request("generate").put("target", "both")) })
        }
    }

    private fun taskPanel(operation: LinearLayout, books: List<JSONObject>, job: JSONObject, writable: Boolean,
                          busy: Boolean, pending: Boolean) {
        operation.addView(label(endpoint?.host.orEmpty(), 17, heading = true))
        val jobState = job.optString("status")
        operation.addView(label(when {
            pending -> "Extinction programmée."
            busy && jobState != "running" -> "Une autre tâche utilise le PC fixe."
            jobState == "running" -> "Génération en cours"
            jobState == "succeeded" -> "Dernière tâche terminée"
            jobState == "failed" -> "Dernière tâche en échec"
            jobState == "interrupted" -> "Dernière tâche interrompue"
            jobState == "stopped" -> "Dernière tâche arrêtée"
            else -> "Aucune tâche lancée"
        }, 15))
        books.firstOrNull { it.optString("id") == job.optString("book") }?.let {
            operation.addView(label(it.optString("title"), 14))
        }
        job.optJSONObject("progress")?.let { progress ->
            operation.addView(ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
                max = 100
                this.progress = progress.optInt("percent")
            })
            operation.addView(label(listOf("${progress.optInt("completed")}/${progress.optInt("total")} fichiers traités",
                progress.optString("current"), progress.optString("stage")).filter { it.isNotBlank() }.joinToString("\n"), 14))
        }
        if (job.optString("log").isNotBlank() || job.optString("error").isNotBlank()) {
            operation.addView(button("Ouvrir le journal") {
                AlertDialog.Builder(this).setTitle("Journal audio").setMessage(
                    listOf(job.optString("error"), job.optString("log")).filter { it.isNotBlank() }.joinToString("\n\n")
                ).setPositiveButton("Fermer", null).show()
            })
        }
        if (job.optBoolean("can_resume")) operation.addView(button("Reprendre la dernière tâche", true, writable) {
            command(request("resume").put("job", job.optString("id")))
        })
        if (jobState == "running") operation.addView(button("Arrêter la tâche", enabled = online) {
            confirm("Arrêter la tâche ?", "Les prises déjà vérifiées pourront servir à la reprise.", "Arrêter") {
                command(request("stop").put("job", job.optString("id")))
            }
        })
        operation.addView(button("Éteindre le PC fixe", enabled = writable) {
            confirm("Éteindre ${endpoint?.host} ?", "Le PC fixe s’éteindra dans une minute.", "Programmer l’extinction") {
                command(request("shutdown"))
            }
        })

    }

    private fun segmentDetails(row: JSONObject, writable: Boolean) {
        val id = row.getString("id")
        val ready = row.optString("status") == "ready"
        val content = column().apply { setPadding(dp(20), 0, dp(20), dp(12)) }
        content.addView(label(row.getString("reason"), 14))
        val dialog = AlertDialog.Builder(this).setTitle(rowLabel(row))
            .setView(ScrollView(this).apply { addView(content) }).setPositiveButton("Fermer", null).create()
        if (ready) {
            content.addView(button("Écouter sur le téléphone") { dialog.dismiss(); listen(id) })
            content.addView(button("Refaire le segment", enabled = writable) {
                dialog.dismiss()
                confirm("Refaire ce segment ?", "La version en service reste disponible jusqu’à validation de la nouvelle prise.", "Refaire") {
                    command(request("retake", id))
                }
            })
            content.addView(button("Refaire des portions", enabled = writable) { dialog.dismiss(); choosePortions(row) })
        } else {
            val allowed = inventory.optBoolean("approved") || row.optInt("rank") == 1
            content.addView(button("Générer ce segment", enabled = writable && allowed) {
                dialog.dismiss()
                command(request("generate", id).put("target", "segment"))
            })
        }
        content.addView(label(row.getString("text"), 15))
        dialog.show()
    }

    private fun choosePortions(row: JSONObject) {
        val portions = row.optJSONArray("spans").objects()
        val labels = portions.map { "${it.optString("emotion")} · ${it.optString("text")}" }
        val selected = BooleanArray(labels.size)
        AlertDialog.Builder(this).setTitle("Portions à refaire")
            .setMultiChoiceItems(labels.toTypedArray(), selected) { _, index, checked -> selected[index] = checked }
            .setNegativeButton("Annuler", null).setPositiveButton("Choisir le ton") { _, _ ->
                val spans = selected.indices.filter { selected[it] }.map { it + 1 }
                if (spans.isEmpty()) { showNotice("Sélectionne au moins une portion."); return@setPositiveButton }
                val tones = inventory.optJSONArray("tones") ?: JSONArray()
                val values = listOf(null, "default") + (0 until tones.length()).map { tones.getString(it) }
                val options = listOf("Conserver le ton actuel", "Ton du manuscrit") + values.drop(2).filterNotNull()
                choose("Ton de la reprise", options) { index ->
                    val action = request("retake", row.getString("id")).put("spans", JSONArray(spans))
                    values[index]?.let { action.put("emotion", it) }
                    command(action)
                }
            }.show()
    }

    private data class Snapshot(val status: JSONObject, val book: String, val inventory: JSONObject)

    private fun fetch(target: AdminEndpoint, selectedBook: String, selectedMode: String, previous: JSONObject?, force: Boolean): Snapshot {
        val next = AdminSsh.query(target, JSONObject().put("action", "status"))
        val known = next.optJSONArray("books").objects()
        val selection = if (known.any { it.optString("id") == selectedBook }) selectedBook else known.firstOrNull()?.optString("id").orEmpty()
        fun revision(data: JSONObject?): List<Any?> {
            val job = data?.optJSONObject("job")
            return listOf(data?.optBoolean("busy"), job?.optString("id"), job?.optString("status"),
                job?.optJSONObject("progress")?.optInt("completed"))
        }
        val catalog = if (selection.isNotEmpty() && (force || revision(previous) != revision(next))) {
            AdminSsh.query(target, JSONObject().put("action", "inventory").put("book", selection).put("mode", selectedMode))
        } else JSONObject()
        return Snapshot(next, selection, catalog)
    }

    private fun applySnapshot(snapshot: Snapshot, resetScroll: Boolean = false) {
        val hasInventory = snapshot.inventory.has("approved")
        val changed = resetScroll || !online || book != snapshot.book || status.toString() != snapshot.status.toString() ||
            (hasInventory && inventory.toString() != snapshot.inventory.toString())
        status = snapshot.status
        online = true
        book = snapshot.book
        if (hasInventory || book.isEmpty()) inventory = snapshot.inventory
        if (hasInventory) prefs.edit().putString("book", book).putString("mode", mode).apply()
        showNotice("")
        if (changed) render(resetScroll)
    }

    private fun refresh(force: Boolean = false) {
        val target = endpoint ?: return
        val selectedBook = book
        val selectedMode = mode
        val previous = status
        work(if (force) "Actualisation du PC fixe…" else null,
            { fetch(target, selectedBook, selectedMode, previous, force) }) { applySnapshot(it) }
    }

    private fun request(action: String, segment: String? = null, selectedMode: String = mode) =
        JSONObject().put("action", action).put("book", book).put("mode", selectedMode).put("segment", segment)

    private fun command(request: JSONObject) {
        val target = endpoint ?: return
        val selectedBook = book
        val selectedMode = mode
        work("Envoi de la commande…", {
            val response = AdminSsh.query(target, request)
            fetch(target, selectedBook, selectedMode, null, true) to response
        }) { (snapshot, response) ->
            val newJob = response.has("id")
            if (newJob) showTask = true
            applySnapshot(snapshot, resetScroll = newJob)
            val message = response.optString("message")
            if (message.isNotBlank()) showNotice(message)
        }
    }

    private fun listen(segment: String, selectedMode: String = mode) {
        if (!foreground || settings) return
        val target = endpoint ?: return
        val action = request("listen", segment, selectedMode)
        stopListening()
        val requestId = playbackRequest
        showAudioNotice("Chargement du segment…")
        audioControl.visibility = View.VISIBLE
        playbackTask = playbackExecutor.submit {
            val result = runCatching {
                val file = File.createTempFile("story-admin-", ".wav", cacheDir)
                try {
                    AdminSsh.audio(target, action, file)
                    file
                } catch (failure: Exception) {
                    file.delete()
                    throw failure
                }
            }
            runOnUiThread {
                if (!foreground || isDestroyed || requestId != playbackRequest) {
                    result.getOrNull()?.delete()
                    return@runOnUiThread
                }
                playbackTask = null
                result.onSuccess(::playDownloadedSegment).onFailure {
                    stopListening(it.message.orEmpty().ifBlank { "Le téléchargement du WAV a échoué." })
                }
            }
        }
    }

    private fun playDownloadedSegment(file: File) {
        playbackFile = file
        runCatching {
            val media = MediaPlayer()
            player = media
            file.inputStream().use { media.setDataSource(it.fd) }
            media.setOnPreparedListener {
                if (player === it) {
                    it.start()
                    showAudioNotice("Lecture du segment sur le téléphone.")
                }
            }
            media.setOnCompletionListener { if (player === it) stopListening() }
            media.setOnErrorListener { source, _, _ ->
                if (player === source) stopListening("Impossible de lire ce WAV.")
                true
            }
            media.prepareAsync()
        }.onFailure { stopListening("Impossible de lire ce WAV.") }
    }

    private fun stopListening(message: String = "") {
        playbackRequest++
        playbackTask?.cancel(true)
        playbackTask = null
        player?.release()
        player = null
        playbackFile?.delete()
        playbackFile = null
        audioControl.visibility = View.GONE
        showAudioNotice(message)
    }

    private fun <T> work(message: String?, background: () -> T, done: (T) -> Unit) {
        if (running) return
        running = true
        if (message != null) showNotice(message)
        handler.removeCallbacks(poll)
        executor.execute {
            val result = runCatching(background)
            runOnUiThread {
                if (isDestroyed) return@runOnUiThread
                running = false
                result.onSuccess(done).onFailure {
                    showNotice(it.message.orEmpty().ifBlank { "Le PC fixe est inaccessible." })
                    if (!settings) { online = false; render() }
                }
                if (foreground && !settings) handler.postDelayed(poll, if (status.optBoolean("busy")) 6500 else 15_000)
            }
        }
    }

    private fun rowLabel(row: JSONObject): String {
        val state = when (row.optString("status")) {
            "ready" -> "Prêt"
            "failed" -> "En échec"
            "invalid" -> "À vérifier"
            else -> "À générer"
        }
        return "Passage ${row.optInt("rank")} · ${row.optString("variant")}\n$state"
    }

    private fun choose(title: String, values: List<String>, selected: (Int) -> Unit) {
        if (running) return
        AlertDialog.Builder(this).setTitle(title).setItems(values.toTypedArray()) { _, index -> selected(index) }
            .setNegativeButton("Annuler", null).show()
    }

    private fun confirm(title: String, message: String, accept: String, action: () -> Unit) {
        if (running) return
        AlertDialog.Builder(this).setTitle(title).setMessage(message).setNegativeButton("Annuler", null)
            .setPositiveButton(accept) { _, _ -> action() }.show()
    }

    private fun showNotice(message: String) {
        notice.text = message
        notice.visibility = if (message.isBlank()) View.GONE else View.VISIBLE
    }

    private fun showAudioNotice(message: String) {
        audioNotice.text = message
        audioNotice.visibility = if (message.isBlank()) View.GONE else View.VISIBLE
    }

    private fun JSONArray?.objects(): List<JSONObject> = if (this == null) emptyList() else
        (0 until length()).mapNotNull { optJSONObject(it) }

    private fun dp(value: Int) = (resources.displayMetrics.density * value + .5f).toInt()
    private fun column() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
    private fun rounded(color: Int, radius: Int) = GradientDrawable().apply { setColor(color); cornerRadius = dp(radius).toFloat() }
    private fun label(value: String, size: Int, heading: Boolean = false) = TextView(this).apply {
        text = value; textSize = size.toFloat(); setTextColor(ink)
        if (heading) typeface = Typeface.create("serif", Typeface.NORMAL)
        setPadding(0, dp(4), 0, dp(6))
    }
    private fun card(parent: LinearLayout) = column().apply {
        background = rounded(surface, 16)
        setPadding(dp(16), dp(12), dp(16), dp(12))
        parent.addView(this, LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) })
    }
    private fun button(value: String, primary: Boolean = false, enabled: Boolean = true, action: () -> Unit) = Button(this).apply {
        text = value; isAllCaps = false; minHeight = dp(48); minimumHeight = dp(48)
        setTextColor(if (primary) Color.WHITE else green); isEnabled = enabled; alpha = if (enabled) 1f else .45f
        background = rounded(if (primary) green else Color.rgb(233, 238, 230), 10)
        setPadding(dp(12), dp(8), dp(12), dp(8))
        layoutParams = LinearLayout.LayoutParams(-2, -2).apply { topMargin = dp(4) }
        setOnClickListener { action() }
    }
    private fun field(parent: LinearLayout, title: String, value: String,
                      kind: Int = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD): EditText {
        val field = EditText(this).apply {
            id = View.generateViewId(); setSingleLine(); inputType = kind; setText(value)
        }
        parent.addView(label(title, 14).apply { labelFor = field.id })
        parent.addView(field, LinearLayout.LayoutParams(-1, -2))
        return field
    }
}
