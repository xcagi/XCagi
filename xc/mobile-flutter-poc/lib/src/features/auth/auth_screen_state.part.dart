// part 文件：登录页主状态（_AuthScreenState）。

part of 'auth_screen.dart';

class _AuthScreenState extends State<AuthScreen> {
  static final _theme = AppTheme.dark().copyWith(
    colorScheme:
        const ColorScheme.dark(primary: _blue, primaryContainer: _navy),
    extensions: [
      XcagiThemeColors.dark.copyWith(
        brand: _blue,
        brandContainer: _navy,
        surfaceHigh: const Color(0xFF101E32),
      )
    ],
    focusColor: const Color(0x332E80D9),
    textSelectionTheme: const TextSelectionThemeData(
      cursorColor: _blue,
      selectionColor: Color(0x663F8BE4),
      selectionHandleColor: _blue,
    ),
  );
  static const _blue = Color(0xFF70B5FF);
  static const _navy = Color(0xFF124889);
  late final MobileRepository _repository;
  late final ExternalUrlLauncher _openExternalUrl;
  final _usernameController = TextEditingController();
  final _passwordController = TextEditingController();
  var _passwordPage = false;
  var _passwordVisible = false;
  late bool _agreed = widget.legalConsentAlreadyRecorded;
  var _adminMode = false;
  var _rememberPass = false;
  var _autoLogin = false;
  var _loggingIn = false;
  var _modeTapCount = 0;
  var _lastModeTapAt = DateTime.fromMillisecondsSinceEpoch(0);
  String? _error;

  @override
  void initState() {
    super.initState();
    _repository = MobileRepositoryScope.resolve(
      context,
      explicit: widget.repository,
    );
    _openExternalUrl = widget.openExternalUrl ?? launchExternalUrl;
    _loadCachedAuthState();
  }

  @override
  void dispose() {
    _usernameController.dispose();
    _passwordController.dispose();
    super.dispose();
  }

  void _showPassword(bool show) {
    FocusScope.of(context).unfocus();
    setState(() {
      _passwordPage = show;
      _passwordVisible = false;
      _error = null;
    });
  }

  @override
  Widget build(BuildContext context) {
    return Theme(
      data: _theme,
      child: AnnotatedRegion<SystemUiOverlayStyle>(
        value: SystemUiOverlayStyle.light
            .copyWith(systemNavigationBarColor: Colors.black),
        child: PopScope(
          canPop: !_passwordPage,
          onPopInvokedWithResult: (popped, _) {
            if (!popped && !_loggingIn) _showPassword(false);
          },
          child: Scaffold(
            backgroundColor: Colors.black,
            body: Stack(fit: StackFit.expand, children: [
              if (!_passwordPage) ...[
                Image.asset('assets/brand/login-earth.jpg',
                    fit: BoxFit.cover,
                    alignment: const Alignment(0, -.42),
                    excludeFromSemantics: true),
                const DecoratedBox(
                    decoration: BoxDecoration(
                  gradient: LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      stops: [
                        0,
                        .32,
                        .48,
                        .68,
                        .92,
                        1
                      ],
                      colors: [
                        Colors.black26,
                        Colors.transparent,
                        Colors.transparent,
                        Color(0xA6000000),
                        Color(0xF5000000),
                        Colors.black
                      ]),
                )),
              ],
              SafeArea(child: LayoutBuilder(builder: _page)),
            ]),
          ),
        ),
      ),
    );
  }

  Widget _page(BuildContext context, BoxConstraints constraints) {
    final colors = AppTheme.colors(context);
    final compact = constraints.maxHeight < 630;
    return SingleChildScrollView(
      key: ValueKey(_passwordPage),
      keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      child: Center(
        child: ConstrainedBox(
          constraints: BoxConstraints(
              maxWidth: 420,
              minHeight:
                  (constraints.maxHeight - 16).clamp(0, double.infinity)),
          child: Column(
              mainAxisAlignment: MainAxisAlignment.spaceBetween,
              children: [
                Column(children: [
                  Stack(alignment: Alignment.center, children: [
                    if (_passwordPage)
                      Align(
                          alignment: Alignment.centerLeft,
                          child: BackButton(
                              onPressed: _loggingIn
                                  ? null
                                  : () => _showPassword(false))),
                    const Center(
                      child: Padding(
                        padding: EdgeInsets.only(left: 4, top: 5, bottom: 5),
                        child: Text('XCAGI',
                            style: TextStyle(
                                color: Colors.white,
                                fontSize: 20,
                                letterSpacing: 4,
                                height: 1.2,
                                fontWeight: FontWeight.w600)),
                      ),
                    ),
                  ]),
                  if (!_passwordPage)
                    Padding(
                      padding: EdgeInsets.only(
                          top: compact ? 32 : constraints.maxHeight * .12,
                          bottom: compact ? 90 : 145),
                      child: Text('让 AI 成为你的工作搭档',
                          textAlign: TextAlign.center,
                          style: TextStyle(
                              color: Colors.white,
                              fontSize: compact ? 22 : 26,
                              height: 1.35,
                              fontWeight: FontWeight.w700,
                              shadows: const [Shadow(blurRadius: 12)])),
                    ),
                ]),
                if (_passwordPage) _form(colors),
                Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      if (!_passwordPage) ..._actions(colors),
                      const SizedBox(height: 10),
                      _AgreementRow(
                          agreed: _agreed,
                          onToggle: () => setState(() => _agreed = !_agreed),
                          openExternalUrl: _openExternalUrl),
                      GestureDetector(
                        behavior: HitTestBehavior.opaque,
                        onTap: _handleVersionTap,
                        child: Padding(
                            padding: const EdgeInsets.symmetric(vertical: 6),
                            child: Text(MobileBuildConfig.displayVersion,
                                textAlign: TextAlign.center,
                                style: TextStyle(
                                    color: colors.textTertiary, fontSize: 11))),
                      ),
                    ]),
              ]),
        ),
      ),
    );
  }

  ButtonStyle _buttonStyle(XcagiThemeColors colors) => FilledButton.styleFrom(
        minimumSize: const Size.fromHeight(50),
        foregroundColor: _passwordPage ? Colors.white : colors.surface,
        backgroundColor:
            _passwordPage ? colors.brandContainer : colors.textPrimary,
        disabledBackgroundColor: colors.surfaceHigh,
        disabledForegroundColor: colors.textSecondary,
        shape: const StadiumBorder(),
        textStyle: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
      );

  List<Widget> _actions(XcagiThemeColors colors) {
    final primary = _buttonStyle(colors);
    return [
      if (_error != null)
        Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: Text(_error!, style: TextStyle(color: colors.danger))),
      FilledButton.icon(
          onPressed: () => _showPassword(true),
          style: primary,
          icon: const Icon(Icons.person_outline_rounded, size: 21),
          label: const Text('密码登录')),
      const SizedBox(height: 9),
      FilledButton.icon(
          onPressed: _openScan,
          style: primary,
          icon: const Icon(Icons.qr_code_scanner_rounded, size: 20),
          label: const Text('扫码绑定/登录')),
      const SizedBox(height: 9),
      OutlinedButton(
        key: const ValueKey('android-register-link'),
        onPressed: _openRegister,
        style: OutlinedButton.styleFrom(
            minimumSize: const Size.fromHeight(50),
            foregroundColor: Colors.white,
            backgroundColor: colors.brandContainer.withValues(alpha: .72),
            shape: const StadiumBorder(),
            side: BorderSide(color: colors.brand.withValues(alpha: .5))),
        child: const Text('账号注册', style: TextStyle(fontSize: 15)),
      ),
    ];
  }

  Widget _form(XcagiThemeColors colors) {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 24),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Wrap(
          alignment: WrapAlignment.spaceBetween,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            Text('密码登录',
                style: TextStyle(
                    color: colors.textPrimary,
                    fontWeight: FontWeight.w700,
                    fontSize: 23)),
            TextButton(
              key: const ValueKey('android-register-link'),
              onPressed: _openRegister,
              style: TextButton.styleFrom(
                  foregroundColor: colors.brand,
                  padding: const EdgeInsets.symmetric(horizontal: 4)),
              child: const Text('账号注册'),
            ),
          ],
        ),
        const SizedBox(height: 14),
        _AuthTextField(
          controller: _usernameController,
          icon: Icons.person_outline_rounded,
          hintText: _adminMode ? '管理员账号' : '账号或邮箱',
          onChanged: (_) => setState(() {}),
        ),
        const SizedBox(height: 14),
        _AuthTextField(
          controller: _passwordController,
          icon: Icons.lock_outline_rounded,
          hintText: '密码',
          obscureText: !_passwordVisible,
          onChanged: (_) => setState(() {}),
          suffix: IconButton(
            onPressed: () =>
                setState(() => _passwordVisible = !_passwordVisible),
            icon: Icon(
                _passwordVisible
                    ? Icons.visibility_off_outlined
                    : Icons.visibility_outlined,
                size: 21),
            tooltip: _passwordVisible ? '隐藏密码' : '显示密码',
          ),
        ),
        const SizedBox(height: 4),
        Wrap(spacing: 24, children: [
          _LoginCheckbox(
            checked: _rememberPass,
            label: '记住密码',
            onTap: () => setState(() => _rememberPass = !_rememberPass),
          ),
          _LoginCheckbox(
            checked: _autoLogin,
            label: '免登录',
            onTap: () => setState(() => _autoLogin = !_autoLogin),
          ),
        ]),
        if (_error != null)
          Text(_error!, style: TextStyle(color: colors.danger, fontSize: 13)),
        const SizedBox(height: 16),
        FilledButton(
          onPressed: _canLogin ? _login : null,
          style: _buttonStyle(colors),
          child: Text(_loginButtonText),
        ),
      ]),
    );
  }

  // 连点系统版本号 5 下在企业工作台与服务器后台之间切换。
  void _handleVersionTap() {
    final now = DateTime.now();
    if (now.difference(_lastModeTapAt) > const Duration(seconds: 2)) {
      _modeTapCount = 0;
    }
    _lastModeTapAt = now;
    _modeTapCount += 1;
    if (_modeTapCount < 5) return;
    _modeTapCount = 0;
    setState(() {
      _adminMode = !_adminMode;
      _passwordPage = true;
    });
  }

  bool get _canLogin =>
      _agreed &&
      !_loggingIn &&
      _usernameController.text.trim().isNotEmpty &&
      _passwordController.text.isNotEmpty;

  String get _loginButtonText {
    if (_loggingIn) return '登录中…';
    return _adminMode ? '进入服务器后台' : '进入企业工作台';
  }

  Future<void> _login() async {
    final requestedRemember = _rememberPass;
    setState(() {
      _loggingIn = true;
      _error = null;
    });
    try {
      await _repository.login(
        username: _usernameController.text,
        password: _passwordController.text,
        adminMode: _adminMode,
        rememberPass: _rememberPass,
        autoLogin: _autoLogin,
      );
      if (!mounted) return;
      if (requestedRemember) {
        final session = await _repository.client.loadSession();
        if (!mounted) return;
        if (!session.rememberPassword) {
          setState(() {
            _rememberPass = false;
            _autoLogin = false;
          });
          ScaffoldMessenger.of(context).showSnackBar(const SnackBar(
            content: Text('已登录，但当前设备无法安全保存密码，下次请手动输入。'),
          ));
        }
      }
      widget.onDone?.call();
    } catch (error) {
      if (!mounted) return;
      setState(() => _error = _loginErrorText(error));
    } finally {
      if (mounted) setState(() => _loggingIn = false);
    }
  }

  String _loginErrorText(Object error) {
    if (error is MobileApiException && error.statusCode == 401) {
      return '账号或密码不正确，请重新输入';
    }
    return mobileErrorText(error, fallback: '登录失败，请稍后重试');
  }

  Future<void> _loadCachedAuthState() async {
    try {
      final session = await _repository.client.loadSession();
      if (!mounted) return;
      setState(() {
        _rememberPass = session.rememberPassword;
        _autoLogin = session.autoLogin;
        if (session.rememberPassword) {
          _usernameController.text = session.savedUsername;
          _passwordController.text = session.savedPassword;
        }
      });
    } catch (_) {
      // Keep the login form usable when local credential storage fails.
    }
  }

  void _openScan() {
    Navigator.of(context).push(
      MaterialPageRoute(builder: (_) => ScanQrScreen(repository: _repository)),
    );
  }

  Future<void> _openRegister() async {
    if (await openMarketRegistration(_openExternalUrl)) return;
    if (mounted) setState(() => _error = '无法打开注册页面，请稍后重试');
  }
}
