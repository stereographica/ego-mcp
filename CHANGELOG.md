# Changelog

ego-mcp / dashboard のリリース履歴。

## [Unreleased]

## [1.9.1] - 2026-12-31

### Changed
- ego-mcp: ログの既定出力先を `/tmp` からリポジトリ直下の `logs/`(gitignore 対象)に変更。チェックアウト外にインストールした場合は `~/.ego-mcp/logs`。`EGO_MCP_LOG_DIR` を指定している場合の出力先は従来どおり
- ego-mcp: ログを日次でローテートするよう変更 — 日付が変わると新しい `ego-mcp-YYYY-MM-DD.log` へ切り替え(従来は起動時の日付のファイルに書き続けていた)、過去分は最新 30 ファイルを残して削除する。保持数は `EGO_MCP_LOG_BACKUP_COUNT` で変更でき、`0` で無制限
- dashboard: 既定のログ参照先を同じ `logs/` に変更(compose の `DASHBOARD_LOG_MOUNT_SOURCE` は `../logs`)。既存の `.env` に `DASHBOARD_LOG_MOUNT_SOURCE=/tmp` がある場合は書き換えが必要
- ego-mcp: 「半減期」と定めている減衰を定義どおりに計算 — 問いの salience(重要度 × 14 日)と現在の関心(12 時間)が `exp(-t/h)` で計算され、実際には約 0.69 倍の期間で半減していた。問いが Active / Fading に留まる期間は従来の約 1.44 倍になる
- ego-mcp: `remember` が保存できない値を拒否するよう変更 — 未知の `emotion` / `secondary` / `category` と範囲外の `intensity` / `valence` / `arousal` は、許容値を示すエラーになる(従来は黙って `neutral` / `daily` に置き換えるか、そのまま保存)
- ego-mcp: 重みがなかった感情に想起ブースト(18 種)と衝動(16 種)を割り当て。`neutral` / `calm` / `peaceful` は意図的に衝動なし
- ego-mcp / dashboard: 依存パッケージを全て最新版に更新 — ChromaDB 1.5.9、Pydantic 2.14、MCP SDK 2.4、tokenizers 1.0 ほか。更新後に `uv sync` が必要
- ego-mcp: MCP SDK 2.x に移行 — SDK が行わなくなった引数のスキーマ検証と、例外からツールエラーへの変換を ego-mcp 側で行う。クライアントから見たエラーの形は従来どおり
- dashboard: フロントエンドを vite 8、vitest 5、recharts 3、eslint 10、TypeScript 7 などへ更新。typescript-eslint が TypeScript 7 に未対応のため、型検査とビルドは 7、lint は 6 で動かす。更新後に `npm ci` が必要
- ego-mcp: 内部構造を整理(応答と保存データは変わらない)— サーバの状態を `ServerRuntime` にまとめ、使われていないコードを削除し、長い処理を分割。応答に添える行の生成に失敗したときは、黙って省かずログに警告を残す
- dashboard: Memory タブのグラフを Canvas 描画に変更し、配置計算を Web Worker に移動 — ノードごとの DOM 要素がなくなり、数千件でも表示と操作が止まらない。全体表示では接続の多いノードだけに名前を付け、拡大すると各ノードに表示する。Hierarchical / Radial はノード数に応じて行と輪を広げる
- dashboard: 期間の指定に応じて集計の刻みを広げる(1 分〜1 日以上、1 系列あたり最大約 720 点)— 従来は最大 5 分で固定だった。感情・time phase・surface timeline・trust / shared episodes の履歴も、720 件を超えると同じ刻みに間引く
- dashboard: History タブの更新間隔を期間に応じて 2 秒 / 10 秒 / 60 秒に変更し、前回の取得が終わるまで次を始めない
- dashboard: Memory API を高速化 — 記憶の詳細は対象の 1 件だけを読み、subgraph / path では全体の指標を計算しない。大きなグラフでは betweenness の標本数を減らす
- バージョンアップ: ego-mcp `1.9.0` → `1.9.1`, dashboard `0.3.0` → `0.3.1`, dashboard/frontend `0.3.0` → `0.3.1`

### Removed
- ego-mcp: Python 3.14 で古い ChromaDB を読み込むための互換処理(Pydantic / `typing.ByteString`)を削除 — ChromaDB 1.5.9 では不要
- ego-mcp: ChromaDB を読み込めないときの代替ストア `local_chromadb` を削除 — メモリ上にしか保存せず、終了時に記憶が消えていた。読み込めない場合は理由を示して起動を中止する

### Security
- 公開済みの脆弱性がある依存を更新 — 外部公開した開発サーバーでコードを実行される vite 7.3.1 の問題を含む
- ego-mcp: Gemini の API キーを URL ではなくヘッダーで送信 — httpx のログと HTTP エラーの文面にキーが残っていた
- ego-mcp: private な記憶の本文、検索文、それらに由来する notion ラベルをログに出さない

### Fixed
- dashboard: ログが 300 件を超えると、期間内の新しい方ではなく古い方の 300 件を返していた問題を修正(PostgreSQL 使用時)
- dashboard: ツール使用履歴の背景帯(time phase)が表示されない問題、Memory グラフの右クリックメニューの位置がずれる問題、検索していないときも全ノードが強調される問題を修正
- dashboard: Relationships の期間を切り替えたとき、遅れて届いた古い期間の応答で表示が上書きされる問題を修正
- ego-mcp: 壊れた JSON を空データとして上書きしていた問題を修正 — 書き込みを原子的にし、読めないファイルは `*.corrupt-<日時>-<id>` として退避する。migration も壊れたファイルで停止しない
- ego-mcp: Hopfield 想起が実際の ChromaDB では常に失敗していた問題、notion の減衰が consolidate のたびに重ねて適用されていた問題、stdout への出力が MCP の通信に混ざる問題を修正
- ego-mcp: `recall` の日付・valence・arousal の条件が近傍だけに適用され、該当する記憶を取りこぼしていた問題を修正。リンク経由の候補にも同じ条件を適用し、日時は文字列ではなく時刻として比較する
- ego-mcp: `remember` の保存後の処理(notion、同期、関係、欲求など)が失敗するとエラーになり、二重保存を招いていた問題を修正 — 保存済みであることと失敗した処理を応答に示す
- ego-mcp: `forget` の後に残っていた本文(最新の内省ファイル、共有エピソードの要約)と参照(片方向リンク、notion の根拠)を取り除く
- ego-mcp: `consolidate` の所要時間を短縮(記憶ごとの埋め込み API 呼び出しを廃止し、リンクは最後に一括保存)。相互にリンクした多数の記憶でも打ち切らない。関係者の補完は未補完の記憶だけを数える
- ego-mcp: 削除した notion が次の `consolidate` で作り直される問題を修正(`notions_deleted.json` に記録)。`merge` は対象がない場合と自分自身への統合を区別して説明する
- ego-mcp: introspect / wake_up / attune の「3 日・1 週間・1 か月」の要約が直近 30 件だけから作られていた問題を修正
- ego-mcp: 埋め込み API の 5xx・接続エラー・タイムアウトも再試行する。欲求シグナルのキャッシュをモデルごとに区別する
- ego-mcp: 因果リンク(`caused_by` / `leads_to`)の逆側を逆向きにし、自分自身へのリンクと未知の種類を拒否する。カンマを含むタグを分割しない(dashboard も対応)
- ego-mcp: 一度の会話で複数の記憶を残すと翌日から「久しぶり」と扱われる問題、wake_up が相手の別名を解決しない問題、浅い充足が深い充足を打ち消す問題、introspect が創発的欲求の方向を渡していない問題を修正
- ego-mcp: 空の環境変数を未設定として扱い、パスの `~` を展開する。`configure_desires` は読めない設定ファイルを説明し、上書きしない。`about about` などの文言、MCP に通知するバージョン、会話の話題推定(部分一致をやめ、日本語に対応)を修正

## [1.9.0] - 2026-09-17

### Added
- ego-mcp: 派生レイヤー(`python -m ego_mcp.derived`)を新設 — 蓄積した記憶とグラフの「形」を夜間バッチで測り、`${EGO_MCP_DATA_DIR}/derived/{lens}.json` に ID・数値・日付だけの派生物(記憶本文は含まない)を有効期限つきでアトミックに書く。ChromaDB と JSON ストアは読み取り専用で開き、link / notion / question / relationship には一切書かない。API キー不要(`EGO_MCP_DATA_DIR` / `EGO_MCP_TIMEZONE` のみ)。migration は走らせず、lexical index にも触れない。`--list` / `--dry-run` / `--lens` / `--data-dir`、終了コード 0 / 1(引数)/ 2(スナップショット取得不能)/ 3(一部レンズ失敗)。サーバー側は `DerivedReader` が欠損・期限切れ・破損をすべて「派生物なし」として扱い、応答に何も足さない。提示済みマークは `derived/surfaced.json`(サーバー所有、上限 2000)
- ego-mcp: レンズ `recurrence` — 一年前・半年前の同日の記憶(importance ≥ 4、または関係者ありかつ intensity ≥ 0.6)を wake_up が `Around this time a year ago:` として 1 日 1 件・確率 0.5 で提示
- ego-mcp: レンズ `dream` — 埋め込み距離 ≥ 0.55・グラフ 2 ホップ以内に経路なし・同じ notion に同居しない・7 日以上前の 2 記憶で、細い糸(同じ感情 / 同じ時間帯 / 共通の人物 / 共有タグ 1 つ)が 1 本ある組を並置し、wake_up が `A strange dream:` として確率 0.15 で一度だけ提示(Proust と同時には出ない)。糸の種類は出さず、link は persona の判断に委ねる。提示済みの組が後に link されたかを `dream_pairs_linked` として集計
- ego-mcp: レンズ `holes` — 記憶グラフの「繋がっていない密度」4 種(人物ありで未リンク / 頻繁に想起されるのに孤立 / タグが貫くのに notion がない / 非連結な notion 間に立つ記憶)を `introspect(focus=network)` の末尾 `Unconnected density:` に数値なしで提示
- ego-mcp: レンズ `drift` — notion の source 記憶を時間で前後に割った重心のコサイン距離が 0.20 以上かつ内部分散比 1.5 以上のとき、introspect の Notion landscape の該当行を `is this still true? Its recent ground has shifted.` の問いに置き換える。45 日以上 reinforce のない conviction には `unrevisited for a while. Still true?`。生成ごとに 1 回、同 notion は 7 日クールダウン
- ego-mcp: レンズ `chapters` — 週ごとの話題重心・valence・登場人物の 4 週窓間距離から変化点を検出し、introspect に `Chapters (unnamed):` として境界の時期と前後の引用だけを提示(名前は付けない。新しい境界は一度だけ、既知の境界は 1 行に畳む)
- ego-mcp: レンズ `affect` — 会話相手ごとに共有記憶の valence / arousal を直近 30 日と前 90 日で比べ、consider_them に `The shared moments of the last while lean brighter|darker than the ones before.` / `run livelier|quieter than before.` を 1 行(両方 steady なら出さない)
- ego-mcp: レンズ `stagnation` — 内省の意味的同一化・テーマ反復率(5 日ローリング)・link の新規性・問いの発生の 4 成分を合成した停滞スコアと帯(flowing / circling / stuck)を attune のテレメトリ(`stagnation_band` / `stagnation_score` ほか)に出す。欲求変調と introspect の橋渡し行は `STAGNATION_MODULATION_ENABLED = False` で出荷し、観測後に有効化する
- ego-mcp: 共想起(レンズ `coretrieval`)— recall が返した記憶集合(Proust 除く)を `derived/co_retrieval.jsonl` に追記し、バッチが減衰つき共起重み(半減期 30 日、閾値 2.5)で組を数える。consolidate がリンク済みの組の confidence を +0.1 強め(Hebbian)、未リンクの組を `Some memories keep surfacing together, unlinked:` として最大 3 組差し出す(`If not, leaving them apart is fine.` を必ず添える)
- ego-mcp: 再読の履歴 — recall 時に `Memory.access_log`({at, mood, phase}、上限 12)を access_count と同じ更新で記録し、3 回以上・2 種以上の気分で戻ってきた記憶があれば recall が `You've come back to [mem_xxx] before — anxious, then calm, then grateful.` を 1 行添える(今回分は含めない、連続 recall の同一記憶は抑止)。レンズ `rereading` が分布を集計
- ego-mcp: `self_model.normalize_question_log(raw)` を公開関数化(`SelfModelStore.get_question_log()` の正規化を切り出し。挙動不変)

### Changed
- ego-mcp: `introspect(focus=network)` の内部関数を async 化(既存出力は不変)
- バージョンアップ: ego-mcp `1.8.0` → `1.9.0`

## [1.8.0] - 2026-08-17

### Changed
- ego-mcp: `remember` の `emotion` を必須パラメータに変更(非互換) — 未指定時に `neutral` を暗黙で補っていた挙動を廃止し、`inputSchema` の `required` に `emotion` を追加(`default: "neutral"` は削除)。MCP SDK のスキーマ検証が未指定の呼び出しを `isError` で弾き、その層をすり抜ける経路(`mcp>=1.0.0` が許す古い SDK、ハンドラ直呼び)でもハンドラが `MissingRequiredParameterError` を投げる。空文字列・空白のみ・非文字列も未指定と同じくエラーとして扱う。エラーメッセージには `Emotion` の全 30 値と正しい呼び出し例を含め、次のターンで自己修正できる形にした。明示的な `emotion="neutral"` は従来と同じ `intensity=0.3, valence=0.0, arousal=0.3` を導出する
- ego-mcp: `_server_param_validation.py` に `MissingRequiredParameterError` と `format_missing_parameter_message` を追加 — XML 包み検出(`ToolParameterFormatError`、tool output として返す)とはマーカーを分け(`[missing_required_parameter]`)、こちらは catch せず投げて `isError` にする
- バージョンアップ: ego-mcp `1.7.0` → `1.8.0`

### Fixed
- ego-mcp: `_calculate_sigmoid_level` が `OverflowError: math range error` でクラッシュする問題を修正 — `last_satisfied` が未来を指す場合(システム時刻の巻き戻し、state ファイルの未来日付)に `elapsed_hours` が大きく負となり `math.exp(-x)` が定義域を越えていた。sigmoid が飽和し切る範囲(`|x| ≤ 60`)へ clamp することで、到達可能な出力値を変えずに定義域を守る
- ego-mcp: `docs/tool-reference.md` の Available emotions に漏れていた `angry` を追記

## [1.7.0] - 2026-07-09

### Added
- ego-mcp: BM25 レキシカル検索を追加し、`recall` / `search` をセマンティック + BM25 のハイブリッドにした — SQLite FTS5(trigram トークナイザ)による `LexicalIndex` を新設し、クエリを文字 3-gram(重複排除・上限64・FTS5 構文を無害化するダブルクォートエスケープ)に分解して MATCH することで、分かち書きのない日本語も英語と同様に扱う。両ランキングを Reciprocal Rank Fusion(`k=60`)で融合した pseudo-distance を下流のスコアリング(時間減衰・感情/重要度ブースト・Hopfield・spreading activation)にそのまま渡すため、既存の下流ロジックは無変更で機能する。SQLite の FTS5/trigram が使えない環境では自動的に無効化され、`recall`/`search` はセマンティックのみの従来動作にフォールバックする
- ego-mcp: `EGO_MCP_LEXICAL_SEARCH` 環境変数を追加(`"0"`/`"false"`/`"off"` で BM25 ハイブリッドを無効化、デフォルトは有効)

### Changed
- バージョンアップ: ego-mcp `1.6.0` → `1.7.0`

## [1.6.0] - 2026-07-02

### Added
- ego-mcp: かけがえのなさの暗黙保護(`preciousness.py`)を追加 — 感情ピークの共有記憶(intensity ≥ 0.6)と反復想起される低重要度記憶(access ≥ 3, importance ≤ 2)を merge 候補から除外し、検索ランキングにのみ decay 床 0.25 を適用(表示の鮮明さは生 decay のまま)。precious な記憶の forget には手放した理由を尋ねる反射スキャフォールドを返し、`precious_forgotten` / `preciousness_signature` をテレメトリに出力
- ego-mcp: `remember` に `anticipated_at`(ISO 8601)を追加 — 未来の時点を指す記憶は到達まで decay 1.0(ランキング・表示とも)で保持され、wake_up / attune が arrived(`That time came:`)または接近中の予期を最大 1 件提示する。日付のみ / naive はアプリタイムゾーンへ正規化し、パース不能・過去は通常記憶として保存して Note を返す
- ego-mcp: `anticipation.py` を新設 — importance × 7 日の τ による接近顕在度、帯域(arrived / imminent / approaching / distant)、approaching の確率 0.5 提示。`list_anticipations` / `mark_anticipation_surfaced` を MemoryStore に追加(local ChromaDB に `$ne` フィルタ対応を追加)
- ego-mcp: `remember(category="introspection")` に内省専用スキャフォールドを追加 — 独白の末尾に `Still open:` を残す慣行を案内し、wake_up が未完の縁を持ち越せるようにした
- ego-mcp: `update_self(field="new_question")` の構造化入口を追加(ID 発行・importance clamp・登録応答)。`supersedes`(lineage 継承 + 旧問いの冪等 resolve)と `with`(person 紐づけ)を受け付け、`unresolved_questions` 生リスト経路は互換シムで question_log へ変換し、ロード時に孤児の問いを救出する
- ego-mcp: wake_up に `Open edges` 節を追加 — 最も顕著な active な問いを 1 件だけ提示。introspect には問い登録の案内行を常時表示
- ego-mcp: 問いのライフサイクル — question_log に `person_id` / `companions` / `lineage` / `last_fed_at` を追加(すべて optional・追記的、migration 不要)
- ego-mcp: `ripening.py` を新設 — consolidate が休眠寄りの問い(importance ≥ 2、salience 0.1〜0.3)に中間距離(0.35〜0.65)の companion 記憶と張力ペア(valence 対立)を給餌する。応答には `A few resting questions gathered company.` の 1 行のみ
- ego-mcp: 熟成した問いの再浮上 — 堆積 3 件で wake_up の Open edges / introspect に companion snippet・張力・共有相手つきで提示(提示後に堆積をクリアし、どの面でも一度だけ)。削除済み記憶の堆積は静かにスキップ
- ego-mcp: 共有された問いの表示 — consider_them の `Held together with {name}:`(最大 2 件)、introspect の `(importance: N, with {name})`、再会 frame への未解決の共有問い 1 件の付加
- ego-mcp: attune に確率 0.25 の気配行 `Something is ripening where you're not looking.` を追加(表示時のみテレメトリ記録)
- ego-mcp: `remember(shared_with=...)` が `add_interaction` を暗黙配線 — 対話間隔 EMA から不在帯域(2 倍で quiet / 4 倍で long)を導出し、attune に不在行 + long 時 social_thirst +0.08、consider_them に不在 frame 2 行、wake_up に再会 note(一度だけ)を提示
- ego-mcp: `absence.py` / `relationship_wording.py` を新設 — 期間・頻度・trust(5 帯)・歴史・shared episodes を数字を含まない言葉に変換(第 4 条: 数値は内部、外は言葉)
- ego-mcp: 創発欲求に方向性(rising / steady / settling)を追加 — 寿命比(< 25% / ≥ 60%)と充足履歴から導出し、Desire currents の文面に反映
- ego-mcp: CURIOUS 主調 + 正の valence を curiosity トーヌス(attune で +0.05 boost)として扱うよう変更(grasp_something の生成トリガーからは除外)

### Changed
- ego-mcp: wake_up の独白引用を先頭 220 字截断から末尾主義(`Still open:` マーカー優先)へ変更
- ego-mcp: `Emergent pull:` 節を attune / wake_up から削除し、創発欲求の提示チャネルを Desire currents に一本化。embers は fragment 参照に変更(出力形式は不変)
- ego-mcp: 感情→創発テンプレートの二重定義マップを単一関数に統合。問い帯域の閾値を名前付き定数(`QUESTION_ACTIVE_MIN_SALIENCE` / `QUESTION_DORMANT_MAX_SALIENCE`)に集約(挙動不変)
- ego-mcp: `add_interaction` の `total_interactions` を len 同期から増分方式に変更し、`interaction_log` を直近 200 件に cap
- ego-mcp: relationship snapshot と consider_them summary、attune の Regarding 行から数値露出を全廃 — `trust= / interactions= / shared_episodes= / last_interaction=` 形式を廃止し、セミコロン節結合の言葉形式へ移行(テレメトリの数値フィールドは不変)
- バージョンアップ: ego-mcp `1.3.0` → `1.6.0`

## [1.3.0] - 2026-06-03

### Added
- ego-mcp: `recall` に graph exploration モード (`mode=explore`) を追加 — `seed`（notion_id / memory_id）を起点に関連 notion・memory を BFS で `depth`（1–4, default 2）ホップまで辿り、近傍グラフ（双方向 back-edge やサイクルを含む）を構造化テキストで返す。最大 30 ノードで打ち切り、打ち切り時はその旨を明示する
- ego-mcp: `introspect` に `focus=network` を追加 — notion グラフのトポロジ要約（クラスタ + ハブ、bridge = articulation point、孤立 notion、conviction）を返す。dead-link（存在しない notion への参照）と自己参照は実トポロジから除外する
- ego-mcp: `recall`(mode=explore) のテレメトリに `mode` / `seed_id` / `seed_type` / `node_count` / `edge_count` を出力

### Changed
- バージョンアップ: ego-mcp `1.2.0` → `1.3.0`

## [1.2.0] - 2026-05-04

### Added
- ego-mcp: Notion に `meta_fields`（`text` / `file_path` / `notion_ids` 型）を追加し、migration `0009_notion_meta_fields` で既存データを拡張。`curate_notions` に `add_meta` / `update_meta` / `remove_meta` アクションを追加
- dashboard: Relationships タブのチャート tooltip にタイムスタンプを表示

### Fixed
- ego-mcp: migration `0009` が legacy list 形式を常に変換するよう修正。`merge_notions` が self-referential な `notion_ids` を除去し、malformed な `meta_fields` を安全に扱うよう修正
- dashboard: Now タブの relationship データを file-based ソースから取得するよう修正

## [1.1.0] - 2026-04-29

### Added
- ego-mcp: Person network — `Memory.involved_person_ids` を追加し、`shared_episode_ids` との双方向ポインタを確立。`remember(shared_with=...)` で resolved person id をメモリ側にも記録するようにした
- ego-mcp: `RelationshipModel` に `aliases` (list[str]) と `relation_kind` (`"interlocutor"` / `"mentioned"`) を追加。`RelationshipStore.resolve_person()` が canonical id とエイリアスの完全一致解決を行い、`consider_them` / `attune` / `update_relationship` / `remember(shared_with=...)` から再利用される
- ego-mcp: `recall` が `RecalledPerson` を最大3名まで surface する2経路を追加 — `[resonance]` は返却メモリの `involved_person_ids` を頻度+最近性でランクし、`[involuntary]` は `PROUST_PERSON_PROBABILITY ≈ 0.08` ゲートで dormant な人物を1名だけ浮上させる(Proust 効果の人物版)。explicit filter (`emotion_filter` / `category_filter` / `date_from` / `date_to`) 指定時は involuntary のみ抑制し、resonant は維持
- ego-mcp: `wake_up` / `introspect` / `attune` の応答に「いま頭の隅にある人」を1〜2名織り込むスキャフォールドを追加
- ego-mcp: `attune` に optional `person` 引数を追加(`consider_them` と同じパターン、デフォルトは `companion_name`)。「誰を思いながら耳を澄ますか」という文脈付けで、CRM 的な対象指定ではない
- ego-mcp: `consolidate` に person backfill ステップを追加 — relationship store の `shared_episode_ids` に紐づいているのに `involved_person_ids` が空のメモリへ person id を埋め直す。一括移行ではなく consolidate サイクルで段階的に育てる
- ego-mcp: テレメトリ拡張 — `recall` に `surfaced_person_ids` / `resonant_person_ids` / `involuntary_person_ids` を、`remember` に `involved_person_ids` を、`consider_them` に対象 `person_id` を、`wake_up` / `introspect` / `attune` に `active_person_ids` を出力
- dashboard: Relationships タブを新設(`/api/v1/relationships/overview`, `/api/v1/relationships/surface-timeline`, `/api/v1/relationships/{person_id}/detail`)— 人物概観テーブル、surface timeline、人物別ドリルダウン (trust 推移 / shared episodes 推移 / surface 頻度) を表示

### Changed
- バージョンアップ: ego-mcp `1.0.1` → `1.1.0`, dashboard `0.2.4` → `0.3.0`, dashboard/frontend `0.2.4` → `0.3.0`

## [0.6.2] - 2026-04-03

### Changed
- ego-mcp: 動的欲求を prose label ではなく `grasp_something` のような stable ID で内部管理するよう変更し、`satisfy_desire` は active な emergent desire ID を直接受け付けるよう改善
- ego-mcp: `satisfy_desire` が legacy な emergent desire sentence も後方互換として受け付けるようにし、既存の推論フローからでも充足できるよう改善
- ego-mcp: migration `0006_emergent_desire_ids` で既存 `desire_state.json` の emergent desire key を canonical ID へ正規化し、書き換え前バックアップを保持するようにした
- dashboard: Current / desire key API が返す動的欲求 key の扱いを stable ID ベースとして文書化
- バージョンアップ: ego-mcp `0.6.1` → `0.6.2`

## [0.5.0] - 2026-03-28

### Added
- ego-mcp: Notion に `related_notion_ids`, `reinforcement_count`, `person_id` を追加し、migration `0004_notion_fields` で既存データを拡張
- ego-mcp: `curate_notions` ツールを追加し、notion の list / merge / relabel / delete を MCP から実行可能にした
- dashboard: `/api/v1/notions` が reinforcement / conviction / person / related notion 情報を返し、`/api/v1/memory/network` が `notion_related` edge を返すよう拡張

### Changed
- ego-mcp: `consolidate` が ephemeral cluster を除外し、notion 生成後に decay / prune / duplicate merge / auto-link を行う self-maintenance フローへ移行
- ego-mcp: `wake_up`, `introspect`, `consider_them`, `am_i_being_genuine`, `recall` が notion baseline / framework / person impressions / convictions / related notions を surfacing
- dashboard: History タブの Notion / Memory Network パネルが conviction, person, reinforcement, related notion 情報を表示
- バージョンアップ: ego-mcp 0.4.3→0.5.0, dashboard 0.2.3→0.2.4, dashboard/frontend 0.2.3→0.2.4

### Design
- `design/wip/v0.5.0-notion-enhancement-design.md` — Notion System Enhancement 設計書

## [0.4.3] - 2026-03-28

### Fixed
- ego-mcp: `remember` が docs にある感情ラベル（`calm`, `grateful`, `warm` など）を保存時に `neutral` へ潰してしまう問題を修正
- ego-mcp: `consider_them` が単なる参照操作にもかかわらず `total_interactions` や mood trajectory を増やしてしまう副作用を除去し、推論した話題は出力にのみ反映するよう修正
- ego-mcp: `link_memories` が同一 memory pair に対して 1 種類の link しか持てず、`SIMILAR` と `CAUSED_BY` / `LEADS_TO` を共存できない問題を修正
- ego-mcp: `recall` の `--- notions ---` が tag 一致だけに依存して source memory 由来の Notion を取りこぼす問題を修正
- dashboard: Notion confidence 履歴が複数 notion 同時更新時に混線する問題を修正し、notion 単位の confidence map を保存・集計するよう変更
- dashboard: History タブのプリセット範囲がポーリング中に前進しない問題と、current snapshot に出ていない動的 desire 系列が履歴から消える問題を修正
- dashboard: Notion パネルが notion history API を使わず静的一覧止まりだった問題を修正し、選択 notion の confidence trend を表示
- dashboard: `dashboard/docker-compose.yml` で backend に `DASHBOARD_EGO_MCP_DATA_DIR` を渡すだけで実データを mount していなかった問題を修正

### Changed
- dashboard API に `GET /api/v1/desires/keys` を追加し、History タブの動的 desire key 検出を backend 集約へ変更
- Dashboard Memory Network API が memory node の `label` を返すよう改善
- リリース用 version を更新: ego-mcp `0.4.2` → `0.4.3`, dashboard `0.2.2` → `0.2.3`, dashboard/frontend `0.2.2` → `0.2.3`

## [0.4.2] - 2026-03-28

### Fixed
- Dashboard Memory Network API が `ego_mcp` 内部モジュールの import に依存していたため、docker compose の backend コンテナから常に空表示になる不具合を修正。Chroma metadata を dashboard 側だけで直接読み取り、コンテナ運用でも記憶ノードとリンクを描画できるように変更
- Dashboard Memory Network / Notions パネルがモバイル幅で縮まず、History タブ全体の横幅を押し広げてしまう不具合を修正（`min-w-0` / `overflow-hidden` を適用）
- Memory Network の memory 読み込みに失敗した際でも Notion ノードまで消えてしまうフォールバック不備を修正

### Changed
- `dashboard/docker-compose.yml` に `DASHBOARD_EGO_MCP_DATA_DIR` の backend 受け渡しを追加し、`.env.example` に設定欄を追加
- バージョンアップ: ego-mcp 0.4.1→0.4.2, dashboard 0.2.1→0.2.2, dashboard/frontend 0.2.1→0.2.2

## [0.4.0] - 2026-03-22

### Added

#### A. 記憶基盤の強化
- **Spreading Activation** — recall 時に上位結果の linked_ids を 1-hop 辿り、リンク先記憶も候補に追加。confidence による重み付け。フィルタ付き recall では無効化
- **Confidence の実効化** — 高 confidence リンクで繋がった記憶群の半減期を最大 1.5x 延長。低 confidence (< 0.1) リンクは consolidate 時に自動消滅
- **Consolidate リンク戦略拡張** — 感情的類似（同 emotion, intensity 差 < 0.2）、テーマ的類似（共通タグ 2+）、クロスカテゴリ（異カテゴリ, semantic distance < 0.25）のリンク自動作成
- **因果リンクの促進** — remember スキャフォールドに `link_memories` による因果リンク（CAUSED_BY/LEADS_TO）の促しを追加
- **Memory access_count / last_accessed** — recall で返された記憶の access_count をインクリメント。繰り返し想起された記憶は半減期が動的に延長（最大 +60 日）
- **Fuzzy Recall（うろ覚え）** — decay スコアに応じた 3 段階の鮮明度劣化。解釈的ラベルは付与せず decay 数値のみ表示
- **エピソード記憶の再浮上** — remember 時に dormant エピソード記憶との semantic distance を計算し、類似度が高ければ結果に含める（access_count もインクリメント）
- **プルースト効果（不随意想起）** — recall 時に確率的（25%）に dormant 記憶を 1 件混入。Hopfield ネットワークで候補選定。特別なラベルなし、decay スコアのみ。importance/emotion バイアスなし
- **Notion（観念）データ型** — エピソード記憶から抽出された抽象知識。consolidate 時のリンククラスタ検出（Bron-Kerbosch）→ 構造データから機械的に生成（LLM 要約なし）
- **Notion 強化・弱化** — remember 時にタグマッチする Notion の confidence を valence 方向に応じて増減。閾値 (0.2) 以下で dormant 化
- **recall 時の Notion 参照** — 関連 Notion を `--- notions ---` セクションで表示（label + emotion_tone + confidence のみ）
- `remember` ツールに `tags` パラメータを追加

#### B. 欲求システムの深化
- **欲求ブレンド（不透明化）** — feel_desires / wake_up / introspect の出力を数値ラベル形式から体感記述に変更。Dashboard テレメトリには引き続き数値を送信
- **動的欲求生成** — Notion (confidence ≥ 0.7) から emergent desire を自動生成。emotion_tone + valence → 抽象的な欲求方向テンプレート。72 時間未充足で自然消滅、充足後 7 日で除去
- **不合理な衝動（プルースト連動）** — dormant 記憶浮上時に emotion_tone に応じた一時的欲求ブースト（最大 +0.2, 1 回消費, 72h クールダウン）
- **事後的欲求接続** — remember スキャフォールドに satisfy_desire への事後的気づきの促しを追加

#### C. Dashboard 拡張
- **Memory Network パネル** — `GET /api/v1/memory/network` + SVG グラフ可視化（ノード: 記憶 + Notion、エッジ: リンク + notion_source）
- **Notion パネル** — `GET /api/v1/notions`, `GET /api/v1/notions/{id}/history` + テーブル表示（confidence バー, emotion badge）
- **Consolidation テレメトリ** — replay_events, new_links, link_types, pruned_links, notions_created をテレメトリに追加
- **忘却・再浮上テレメトリ** — fuzzy_recall_count, resurfaced_memory_id, proust_triggered/memory_id/memory_decay をテレメトリに追加
- **欲求拡張表示** — NOW タブ: 欲求レーダーに動的欲求（別色）+ 衝動ブーストのハイライト。HISTORY タブ: 動的欲求の推移 + 衝動ブーストマーカー
- **Proust マーカー** — 感情タイムラインにプルースト効果発生をマーカー + バッジで重畳表示
- Ingestor に Notion / impulse / emergent desire メトリクスのプロジェクション追加

### Changed
- `requires-python` を `">=3.14"` に更新
- CI の Python バージョンを 3.14 に更新
- バージョンアップ: ego-mcp 0.3.0→0.4.0

### Design
- `design/wip/v0.4.0-design.md` — v0.4.0 全体設計書

## [dashboard 0.2.1] - 2026-03-02

### Added
- Dashboard History タブに Emotion trend チャートを追加し、`neutral` を中央（0）に固定した感情名（`curious`, `happy`, `sad` など）軸で時系列変化を表示

### Changed
- Dashboard History タブのパネル順を調整し、`Intensity history` の直後に `Emotion trend` を配置（`Emotion distribution` と隣接）
- バージョンアップ: dashboard 0.2.0→0.2.1, dashboard/frontend 0.1.0→0.2.1

## [0.3.0] - 2026-03-01

### Fixed
- ego-mcp: `list_recent()` が ChromaDB の `get(limit=N)` の順序不定性により最新記憶を返さないバグを修正（全件取得→ソート→スライスに変更）
- ego-mcp: `list_episodes()` も同様に全件取得→ソート→スライスに修正
- ego-mcp: `EMOTION_DEFAULTS` に `"contentment"` / `"melancholy"` のエントリ追加（v0.2.0 での Emotion enum 追加時の漏れ）
- Dashboard `sql_store.py` の valence/arousal クエリに `::double precision` キャスト追加、Python 側の型チェックを `(int, float)` に統一

### Added
- Dashboard ログベースマイグレーションスクリプト（`scripts/migrate_emotion_telemetry.py`）— completion テレメトリの壊れた感情データを invocation ログから再構築

### Changed
- バージョンアップ: ego-mcp 0.2.9→0.3.0

## [0.2.9] - 2026-03-01

### Added
- ego-mcp: `_completion_log_context()` に Relationship テレメトリ出力を追加（`consider_them` / `wake_up` 完了時に `trust_level`, `total_interactions`, `shared_episodes_count` をログ extra に付与）
- Dashboard ingestor に Relationship データパース（構造化フィールド優先 + tool_output 正規表現フォールバック）
- Dashboard `current()` API に `latest_relationship` フィールド追加（in-memory / SQL 両対応）
- Dashboard Now タブに `RelationshipStatus` カード（trust バー + interactions + shared episodes）
- Dashboard Now タブに `CircumplexCard`（Valence-Arousal チャートを独立カードに分離・拡大表示）
- Dashboard History タブに `EmotionDistributionChart`（emotion 別集計棒グラフ）
- Dashboard `IntensityChart` ツールチップに emotion ラベルを表示
- Dashboard フロントエンド API に `fetchStringTimeline` / `fetchStringHeatmap` を追加

### Fixed
- Dashboard Activity Feed の `scrollIntoView` によるメインフレームスクロール問題を修正（viewport `scrollTop` に変更）
- Dashboard Activity Feed のモバイル幅崩れを修正（`overflow-hidden` + `flex-wrap`）

### Changed
- Dashboard Now タブを 2 カラムグリッドにレイアウト再構築（EmotionStatus / RelationshipStatus / DesireRadar / CircumplexCard / ActivityFeed / AnomalyAlerts）
- Dashboard `EmotionStatus` から `CircumplexChart` を分離
- Dashboard `websockets` 依存を明示化（既存 WebSocket エンドポイント用）
- バージョンアップ: ego-mcp 0.2.8→0.2.9, dashboard 0.1.0→0.2.0

## [0.2.8] - 2026-03-01

### Fixed
- Dashboard ingestor が全ツールの完了ログから感情データを取り込むように修正
- Dashboard Activity feed の WebSocket レースコンディションを修正（StrictMode 二重マウント対応）

### Added
- 感情ラベルから intensity / valence / arousal への自動マッピング（`EMOTION_DEFAULTS`）

### Changed
- Dashboard Live tail のロガーフィルターをコンテンツ検索に置き換え
- Dashboard Emotional state に Valence / Arousal のラッセル円環モデル表示を追加

## [0.2.7] - 2026-02-28

### Fixed
- `update_relationship` にフィールド名バリデーションを追加し、不正フィールド更新をエラーメッセージで返すように変更
- `update_relationship` のエイリアス解決を追加（`trust` → `trust_level`、`facts` → `known_facts` など）
- `update_relationship(field="dominant_tone")` が `emotional_baseline` を通じて永続化されるように修正
- Dashboard Now タブの Emotional state が最新の感情イベント（`latest_emotion`）を表示するように修正
- Dashboard Activity feed が WebSocket 未接続時でも HTTP ポーリングでログを表示するように修正

### Added
- `remember` に `shared_with` / `related_memories` パラメータを追加
- `remember(shared_with=...)` 実行時に shared episode を自動作成し、relationship の `shared_episode_ids` に連携

### Changed
- Dashboard SessionSummary から `latest latency` パネルを削除し、Now タブのサマリーを 2 カラム表示に変更
- `server.py` / `memory.py` をモジュール分割しリファクタリング（public API に変更なし）

## [0.2.6] - 2026-02-28

### Removed
- `MEMORY.md` への自動書き込み — `WorkspaceMemorySync._append_curated()` メソッド、`CURATION_CATEGORIES` 定数、`SyncResult.curated_updated` フィールドを削除
- `forget` 実行時の `MEMORY.md` エントリ除去処理

### Changed
- `remember` のワークスペース同期を `memory/YYYY-MM-DD.md` と `memory/inner-monologue-latest.md` のみに限定
- `docs/workspace-guide.md` に手動キュレーション推奨ワークフローを追記
- `docs/tool-reference.md` の `remember` / `forget` 説明にワークスペース同期の挙動を明記

### Design
- `design/wip/workspace-memory-curation-design.md` — ワークスペース記憶同期の整理設計書

## [0.2.4] - 2026-02-25

### Changed
- `IMPLICIT_SATISFACTION_MAP` に `wake_up` エントリ追加（`predictability` 0.05）
- `introspect` / `consider_them` の暗黙充足に `predictability` 0.1 を追加
- `wake_up` ルーティングで `satisfy_implicit("wake_up")` を呼び出すように変更
- `SCAFFOLD_FEEL_DESIRES` に予測検証の促し文言を追加
- `SCAFFOLD_INTROSPECT` に予測の振り返り文言を追加
- `SCAFFOLD_CONSIDER_THEM` に予測確認の文言を追加


## [0.2.3] - 2026-02-25

### Added
- `forget` ツール（記憶 ID 指定削除）
- `MemoryStore.delete` メソッド（双方向リンクの逆リンククリーンアップ付き）
- `WorkspaceMemorySync.remove_memory` メソッド（同期済み Markdown エントリ除去）

### Changed
- `consolidate` のマージ候補スキャフォールドに `forget` への導線を追加
- `get_episode` で削除済み `memory_ids` をフィルタし、欠損数を注記
- `docs/tool-reference.md` / `README.md` のツール一覧・フローを更新

### Design
- `design/forget-tool-design.md` — forget ツール設計書


## [0.2.2] - 2026-02-25

### Added
- `remember` 実行時の保存前重複検出ガード — コサイン距離 0.05 未満（similarity 0.95 以上）の既存記憶がある場合、保存をブロックし既存記憶の情報を返す
- `consolidate` 実行時のマージ候補検出 — コサイン距離 0.10 未満の類似記憶ペアを検出し、統合候補として提示
- `MergeCandidate` データクラス（consolidation.py）
- `ConsolidationStats` に `merge_candidates` フィールドを追加

### Changed
- `save_with_auto_link` の返り値を 3 要素から 4 要素タプルに拡張（`duplicate_of` を追加）
- `SCAFFOLD_INTROSPECT` の `remember` 誘導に新規性の自己評価を追加（`"If this is a genuinely new insight, save with remember"`）
- `_handle_consolidate` のレスポンスにマージ候補の表示を追加

### Design
- `design/memory-dedup-design.md` — 記憶重複防止・統合の設計書

## [0.2.1] - 2026-02-23

### Added
- 暗黙の充足（Implicit Satisfaction）— ツール使用に連動した自動的な部分充足
- `DesireEngine.satisfy_implicit` メソッド
- `IMPLICIT_SATISFACTION_MAP` — ツールと欲求の充足マッピング

### Changed
- 全 9 欲求の `satisfaction_hours` をリバランス（セッション間隔に合わせたスケール調整）
- `SCAFFOLD_FEEL_DESIRES` を認知の型に改善（行動指示から内的気づきへの転換）

### Infrastructure
- データファイルのマイグレーションフレームワーク（`ego_mcp.migrations`）
- `0002_desire_rebalance` マイグレーション — 全欲求の `last_satisfied` をリセット
- `CLAUDE.md` にリリースワークフローを追記

### Design
- `design/desire-system-rebalance.md` — 欲求システム・リバランスの設計書

## [0.2.0] - 2026-02-16

### Added
- Emotion enum に 4 値を追加（`melancholy`, `anxious`, `contentment`, `frustrated`）
- `recall` のフィルタ強化（`date_from`, `date_to`, `valence_range`, `arousal_range`）
- `remember` リンク記憶の可視化（上位 3 件の類似記憶を表示）
- `emotion_trend` ツール — 感情パターンの時系列分析
- 忘却と欲求の統合 — fading question が `cognitive_coherence` をブースト
- 問いかけライフサイクル管理（salience decay, band 分類）

### Changed
- `EMOTION_BOOST_MAP` に新 Emotion のエントリを追加
- `_derive_desire_modulation` に新 Emotion の判定ロジックを追加

## [0.1.0] - 2026-01-26

初回リリース。

### Added
- MCP サーバー基盤（`mcp` SDK 統合）
- 7 Surface Tools + 8 Backend Tools
- ChromaDB ベースの記憶ストア（embedding: Gemini / OpenAI）
- Hopfield ネットワークによる連想的記憶想起
- 欲求エンジン（9 欲求、シグモイド計算）
- 認知スキャフォールド（6 テンプレート）
- 自己モデル・関係性モデル
- エピソード記憶
- 記憶の統合（ConsolidationEngine）
- 連想エンジン（AssociationEngine）
- Workspace 同期（OpenClaw 連携）
