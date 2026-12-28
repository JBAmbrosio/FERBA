package net.ferba.checador

import android.annotation.SuppressLint
import android.graphics.Bitmap
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat

/**
 * Vacaciones y permisos dentro de la tableta: la misma pagina /permisos de Odoo en
 * una vista web. Entra con la entrada de un solo uso que el servidor dio tras validar
 * el NIP; solo navega dentro de /permisos; al terminar (el trabajador sale, se acaba
 * el tiempo o toca "Volver al checador") borra cookies, cache e historial para que el
 * siguiente en la tableta no encuentre nada del anterior.
 */
class PermisosActivity : AppCompatActivity() {

    companion object {
        const val EXTRA_URL = "url"
        const val EXTRA_MINUTOS = "minutos"
        private const val RUTA = "/permisos"
        /** La pagina manda aqui cuando la sesion termina: es la senal para cerrar. */
        private const val LISTO = "/permisos/listo"
        /** Margen sobre el tiempo de la pagina: ella cierra primero; esto es el respaldo. */
        private const val MARGEN_MS = 30_000L
    }

    private val reloj = Handler(Looper.getMainLooper())
    private val inactividad = Runnable { terminar() }
    private var limiteMs = 0L
    private var web: WebView? = null
    private lateinit var servidor: Uri
    private lateinit var cargando: View
    private lateinit var error: View
    private var limpia = false
    private var primeraPagina = true

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val url = intent.getStringExtra(EXTRA_URL).orEmpty()
        // La entrada sirve una vez: si Android recrea la pantalla, no hay a que volver.
        if (savedInstanceState != null || !url.startsWith("$RUTA/t/")) {
            finish()
            return
        }
        setContentView(R.layout.activity_permisos)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        ViewCompat.setOnApplyWindowInsetsListener(findViewById(R.id.raiz)) { v, insets ->
            val b = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            v.setPadding(b.left, b.top, b.right, b.bottom)
            insets
        }
        cargando = findViewById(R.id.cargando)
        error = findViewById(R.id.error)
        findViewById<Button>(R.id.volver).setOnClickListener { terminar() }
        findViewById<Button>(R.id.errorVolver).setOnClickListener { terminar() }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                val w = web
                if (w != null && w.canGoBack()) w.goBack() else terminar()
            }
        })

        servidor = Uri.parse(Config.servidor(this))
        val minutos = intent.getIntExtra(EXTRA_MINUTOS, 3).coerceIn(1, 60)
        limiteMs = minutos * 60_000L + MARGEN_MS

        val w = findViewById<WebView>(R.id.web)
        web = w
        w.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = false
            allowFileAccess = false
            allowContentAccess = false
            setSupportMultipleWindows(false)
            javaScriptCanOpenWindowsAutomatically = false
            cacheMode = WebSettings.LOAD_NO_CACHE
            userAgentString = "$userAgentString FerbaChecador/${BuildConfig.VERSION_NAME}"
        }
        CookieManager.getInstance().apply {
            setAcceptCookie(true)
            setAcceptThirdPartyCookies(w, false)
        }
        // Sin esto la pagina no puede mostrar sus "¿Seguro?" (confirm) ni avisos (alert).
        w.webChromeClient = WebChromeClient()
        w.setDownloadListener { _, _, _, _, _ -> }
        w.webViewClient = Cliente()
        // La credencial de la tableta solo viaja en esta primera peticion: el servidor
        // canjea la entrada solo si viene de la misma tableta que la pidio.
        w.loadUrl(Config.servidor(this) + url, mapOf("X-Checador-Token" to Config.token(this)))
        tocar()
    }

    /** Solo /permisos del mismo servidor; lo demas no se abre. */
    private fun permitida(u: Uri): Boolean {
        val ruta = u.path.orEmpty()
        return u.scheme == servidor.scheme && u.host == servidor.host && u.port == servidor.port &&
            (ruta == RUTA || ruta.startsWith("$RUTA/"))
    }

    private fun esListo(u: Uri) = permitida(u) && u.path == LISTO

    private inner class Cliente : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            if (esListo(request.url)) {
                cerrarPronto()
                return true
            }
            return !permitida(request.url)
        }

        override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) {
            // La salida llega como redireccion de un POST: aqui tambien se detecta.
            if (esListo(Uri.parse(url.orEmpty()))) cerrarPronto()
        }

        override fun onPageFinished(view: WebView?, url: String?) {
            if (limpia || view == null) return
            val u = Uri.parse(url.orEmpty())
            if (esListo(u)) {
                cerrarPronto()
                return
            }
            cargando.visibility = View.GONE
            // "Atras" no debe volver a la entrada de un solo uso.
            if (primeraPagina && permitida(u) && !u.path.orEmpty().startsWith("$RUTA/t/")) {
                primeraPagina = false
                view.clearHistory()
            }
        }

        override fun onReceivedError(
            view: WebView, request: WebResourceRequest, err: WebResourceError,
        ) {
            if (!request.isForMainFrame || limpia) return
            cargando.visibility = View.GONE
            view.visibility = View.INVISIBLE
            error.visibility = View.VISIBLE
        }
    }

    /** Cierra en el siguiente ciclo: la vista web no se destruye desde su propio aviso. */
    private fun cerrarPronto() {
        if (!limpia) reloj.post { terminar() }
    }

    // ------------------------------------------------------------------
    // Tiempo sin uso: la pagina cierra la sesion sola; si no pudo, cierra la tableta.
    // ------------------------------------------------------------------
    private fun tocar() {
        reloj.removeCallbacks(inactividad)
        reloj.postDelayed(inactividad, limiteMs)
    }

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (ev.actionMasked == MotionEvent.ACTION_DOWN) tocar()
        return super.dispatchTouchEvent(ev)
    }

    override fun onResume() {
        super.onResume()
        ocultarBarras()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) ocultarBarras()
    }

    private fun ocultarBarras() {
        WindowInsetsControllerCompat(window, window.decorView).apply {
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            hide(WindowInsetsCompat.Type.systemBars())
        }
    }

    /** Si la pantalla deja de verse (se apaga, otra app), la sesion no se queda abierta. */
    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations) terminar()
    }

    override fun onDestroy() {
        limpiar()
        super.onDestroy()
    }

    private fun terminar() {
        limpiar()
        if (!isFinishing) finish()
    }

    /** Borra todo rastro del trabajador. Se puede llamar varias veces. */
    private fun limpiar() {
        if (limpia) return
        limpia = true
        reloj.removeCallbacksAndMessages(null)
        CookieManager.getInstance().apply {
            removeAllCookies(null)
            flush()
        }
        WebStorage.getInstance().deleteAllData()
        web?.let { w ->
            w.stopLoading()
            w.clearHistory()
            w.clearCache(true)
            w.clearFormData()
            (w.parent as? ViewGroup)?.removeView(w)
            w.destroy()
        }
        web = null
    }
}
