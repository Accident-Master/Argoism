# R6.1 第三方说明

Argoism 新增工程代码沿用项目 MIT。此目录保留上游许可和通知，均使用未修改版本。以下为本次前端产物和独立排版环境的依赖范围。未改变既有科学执行器、WebView2 宿主和数据库的许可范围。仓库不包含第三方二进制、商业字库、训练资料、期刊模板或 Stata。

|项目与上游|版本|用途与交付方式|许可及义务|
|---|---|---|---|
|[Dagre](https://registry.npmjs.org/@dagrejs/dagre/-/dagre-1.1.5.tgz) 与 [Graphlib](https://registry.npmjs.org/@dagrejs/graphlib/-/graphlib-2.2.4.tgz)|1.1.5、2.2.4|分层布局及传递图算法，打入本地 UI|MIT，随 UI 保留署名及许可|
|[React](https://www.npmjs.com/package/react/v/19.1.1)、[React DOM](https://www.npmjs.com/package/react-dom/v/19.1.1)、[Scheduler](https://www.npmjs.com/package/scheduler/v/0.26.0)|19.1.1、19.1.1、0.26.0|沿用组件和传递调度库，打入 UI|MIT，随 UI 保留署名及许可|
|[esbuild](https://www.npmjs.com/package/esbuild/v/0.25.9)、@esbuild/win32-x64|0.25.9|沿用本机构建工具，不随 UI 分发|MIT|
|[Playwright](https://www.npmjs.com/package/playwright/v/1.55.0) 与 playwright-core|1.55.0|本地窗口验收，不分发|Apache-2.0，保留 LICENSE、NOTICE|
|[python-docx](https://pypi.org/project/python-docx/1.2.0/)|1.2.0|独立环境，Word 编辑表|MIT|
|[lxml](https://pypi.org/project/lxml/6.0.2/)|6.0.2|docx 传递 XML 依赖|BSD 及组件例外，见 LICENSES|
|[typing_extensions](https://pypi.org/project/typing-extensions/4.15.0/)|4.15.0|docx 传递依赖|PSF-2.0|
|[svgwrite](https://pypi.org/project/svgwrite/1.4.3/)|1.4.3|矢量区间图|MIT|
|[Pillow](https://pypi.org/project/pillow/12.2.0/)|12.2.0|高分辨率 Word 图|MIT-CMU 及原包组件许可|

打包前端时需同时保留此目录中对应的 MIT 全文。上述 JS MIT 许可不要求提供项目源码。渲染器仅通过 requirements-r61.txt 安装到本机，禁止把本次安装环境当作已审查的可再分发整包。未来若重分发 wheel 或原生动态库，需按具体构建逐一核对 Pillow、lxml 附带编解码和 XML 组件的通知、可替换和相应源码提供义务。本轮不交付这些库的副本。字体调用 Windows 本机微软雅黑、宋体、Times New Roman，SVG 可回退 sans-serif，未嵌入字体文件。版式为自制，未复制投稿模板或 NC 文本。
