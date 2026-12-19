import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  ArrowDownLeft,
  ArrowLeftRight,
  ArrowUpRight,
  BadgeCheck,
  Banknote,
  Bell,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  Clock3,
  CreditCard,
  FileCheck2,
  FileClock,
  Fingerprint,
  LayoutDashboard,
  LoaderCircle,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Wallet,
  X,
} from "lucide-react";

type View = "overview" | "ledger" | "accounts" | "payments";
type EntrySide = "debit" | "credit";
type AccountType = "asset" | "liability" | "equity" | "revenue" | "expense" | "clearing";

type Account = {
  id: string;
  code: string;
  name: string;
  currency: string;
  account_type: AccountType;
  normal_balance: EntrySide;
  is_active: boolean;
  debit_total: string;
  credit_total: string;
  balance: string;
};

type Entry = {
  id: string;
  account_id: string;
  line_number: number;
  side: EntrySide;
  amount: string;
  memo: string | null;
};

type Transaction = {
  id: string;
  currency: string;
  status: string;
  description: string;
  source_type: string | null;
  source_reference: string | null;
  reversal_of_id: string | null;
  created_at: string;
  posted_at: string | null;
  entries: Entry[];
};

type Payment = {
  id: string;
  provider: string;
  provider_payment_id: string;
  amount: string;
  currency: string;
  status: string;
  captured_amount: string;
  refunded_amount: string;
  created_at: string;
};

type PaymentEvent = {
  id: string;
  event_id: string;
  provider: string;
  payment_id: string;
  event_type: string;
  amount: string;
  status: string;
  attempts: number;
  manual_retries: number;
  last_error: string | null;
  received_at: string;
  processed_at: string | null;
};

const api = async <T,>(path: string, init?: RequestInit): Promise<T> => {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    throw new Error(typeof detail === "string" ? detail : `Request failed (${response.status})`);
  }
  return body as T;
};

const addDecimals = (values: string[]) => {
  if (!values.length) return "0";
  const parts = values.map((value) => {
    const negative = value.startsWith("-");
    const unsigned = negative ? value.slice(1) : value;
    const [whole, fraction = ""] = unsigned.split(".");
    return { negative, whole: whole || "0", fraction };
  });
  const scale = Math.max(...parts.map((part) => part.fraction.length));
  const total = parts.reduce((sum, part) => {
    const magnitude = BigInt(part.whole + part.fraction.padEnd(scale, "0"));
    return sum + (part.negative ? -magnitude : magnitude);
  }, 0n);
  const negative = total < 0n;
  const digits = (negative ? -total : total).toString().padStart(scale + 1, "0");
  const normalized = scale ? `${digits.slice(0, -scale)}.${digits.slice(-scale)}` : digits;
  return `${negative ? "-" : ""}${normalized}`;
};

const formatMoney = (amount: string, currency: string) => {
  const negative = amount.startsWith("-");
  const unsigned = negative ? amount.slice(1) : amount;
  const [wholeRaw, fractionRaw = ""] = unsigned.split(".");
  const whole = BigInt(wholeRaw || "0").toLocaleString("en-US");
  const significantFraction = fractionRaw.replace(/0+$/, "");
  const minimumDigits = currency === "JPY" ? 0 : currency === "KWD" || currency === "BHD" ? 3 : 2;
  const fraction =
    significantFraction.length < minimumDigits
      ? significantFraction.padEnd(minimumDigits, "0")
      : significantFraction;
  return `${negative ? "−" : ""}${currency} ${whole}${fraction ? `.${fraction}` : ""}`;
};

const shortId = (id: string) => `${id.slice(0, 8)}…${id.slice(-4)}`;
const humanDate = (value: string | null) =>
  value
    ? new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeStyle: "short" }).format(
        new Date(value),
      )
    : "—";

const accountTypeLabel: Record<AccountType, string> = {
  asset: "Asset",
  liability: "Liability",
  equity: "Equity",
  revenue: "Revenue",
  expense: "Expense",
  clearing: "Clearing",
};

function App() {
  const [view, setView] = useState<View>("overview");
  const [currency, setCurrency] = useState("USD");
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [transactions, setTransactions] = useState<Transaction[]>([]);
  const [payments, setPayments] = useState<Payment[]>([]);
  const [paymentEvents, setPaymentEvents] = useState<PaymentEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [activeTransaction, setActiveTransaction] = useState<Transaction | null>(null);
  const [modal, setModal] = useState<"journal" | "account" | null>(null);
  const [operationsKey, setOperationsKey] = useState<string | null>(null);
  const [retryEventId, setRetryEventId] = useState<string | null>(null);

  const refresh = useCallback(
    async (quiet = false) => {
      if (quiet) setRefreshing(true);
      else setLoading(true);
      setError(null);
      try {
        const query = new URLSearchParams({ currency, limit: "100" });
        const [nextAccounts, nextTransactions, nextPayments, nextPaymentEvents] = await Promise.all(
          [
            api<Account[]>(`/v1/accounts/summary?currency=${currency}`),
            api<Transaction[]>(`/v1/ledger/transactions?${query.toString()}`),
            api<Payment[]>("/v1/payments?limit=100"),
            api<PaymentEvent[]>("/v1/payment-events?limit=100"),
          ],
        );
        setAccounts(nextAccounts);
        setTransactions(nextTransactions);
        setPayments(nextPayments);
        setPaymentEvents(nextPaymentEvents);
        setActiveTransaction((active) =>
          active
            ? (nextTransactions.find((transaction) => transaction.id === active.id) ?? active)
            : null,
        );
      } catch (reason) {
        setError(reason instanceof Error ? reason.message : "Could not load ledger data.");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [currency],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 4200);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const filteredTransactions = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return transactions;
    return transactions.filter((transaction) =>
      [
        transaction.description,
        transaction.id,
        transaction.source_type,
        transaction.source_reference,
      ].some((value) => value?.toLowerCase().includes(needle)),
    );
  }, [transactions, search]);

  const debitVolume = addDecimals(
    transactions.flatMap((transaction) =>
      transaction.entries.filter((entry) => entry.side === "debit").map((entry) => entry.amount),
    ),
  );
  const creditVolume = addDecimals(
    transactions.flatMap((transaction) =>
      transaction.entries.filter((entry) => entry.side === "credit").map((entry) => entry.amount),
    ),
  );

  const handleJournal = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      await api<Transaction>("/v1/ledger/transactions", {
        method: "POST",
        body: JSON.stringify({
          currency,
          description: form.get("description"),
          source_type: "operations_console",
          source_reference: form.get("source_reference"),
          lines: [
            {
              account_id: form.get("debit_account"),
              side: "debit",
              amount: form.get("amount"),
              memo: form.get("debit_memo") || null,
            },
            {
              account_id: form.get("credit_account"),
              side: "credit",
              amount: form.get("amount"),
              memo: form.get("credit_memo") || null,
            },
          ],
        }),
      });
      setModal(null);
      setNotice("Journal posted and account balances updated.");
      await refresh(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Journal could not be posted.");
    }
  };

  const handleAccount = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const type = String(form.get("account_type")) as AccountType;
    const normalBalance: EntrySide = ["asset", "expense"].includes(type) ? "debit" : "credit";
    try {
      await api<Account>("/v1/accounts", {
        method: "POST",
        body: JSON.stringify({
          code: form.get("code"),
          name: form.get("name"),
          currency,
          account_type: type,
          normal_balance: normalBalance,
        }),
      });
      setModal(null);
      setNotice("Ledger account created.");
      await refresh(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Account could not be created.");
    }
  };

  const handleReverse = async (transaction: Transaction) => {
    try {
      const reversal = await api<Transaction>(
        `/v1/ledger/transactions/${transaction.id}/reversals`,
        {
          method: "POST",
          body: JSON.stringify({
            source_type: "operations_console_reversal",
            source_reference: `reverse-${transaction.id}`,
            description: `Compensating reversal: ${transaction.description}`.slice(0, 500),
          }),
        },
      );
      setActiveTransaction(reversal);
      setNotice("Compensating journal posted. Original entries remain unchanged.");
      await refresh(true);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Reversal could not be posted.");
    }
  };

  const retryPaymentEvent = async (eventId: string, key: string) => {
    try {
      await api<PaymentEvent>(`/v1/payment-events/${eventId}/retry`, {
        method: "POST",
        headers: { "X-ReconAI-Operations-Key": key },
      });
      setOperationsKey(key);
      setRetryEventId(null);
      setNotice("Dead-letter event requeued. Its lifetime attempt history is preserved.");
      await refresh(true);
    } catch (reason) {
      setOperationsKey(null);
      setError(reason instanceof Error ? reason.message : "Payment event could not be retried.");
      throw reason;
    }
  };

  const activeAccounts = accounts.filter((account) => account.is_active);
  const paymentsInCurrency = payments.filter((payment) => payment.currency === currency);
  const readyForJournal = activeAccounts.length >= 2;

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand-row">
          <div className="brand-mark">
            <span>R</span>
            <i />
          </div>
          <div className="brand-copy">
            <strong>
              recon<span>ai</span>
            </strong>
            <small>PAYMENTS OPERATIONS</small>
          </div>
          <button className="icon-button sidebar-toggle" aria-label="Collapse navigation">
            <ChevronDown size={16} />
          </button>
        </div>

        <div className="workspace-switcher">
          <div className="workspace-icon">N</div>
          <div>
            <strong>Northstar Payments</strong>
            <span>Development workspace</span>
          </div>
          <ChevronDown size={15} className="workspace-chevron" />
        </div>

        <nav className="navigation" aria-label="Main navigation">
          <p className="nav-label">WORKSPACE</p>
          <NavButton
            active={view === "overview"}
            icon={<LayoutDashboard size={17} />}
            label="Overview"
            onClick={() => setView("overview")}
          />
          <NavButton
            active={view === "ledger"}
            icon={<BookOpen size={17} />}
            label="Ledger"
            onClick={() => setView("ledger")}
            count={transactions.length}
          />
          <NavButton
            active={view === "accounts"}
            icon={<Wallet size={17} />}
            label="Accounts"
            onClick={() => setView("accounts")}
          />
          <NavButton
            active={view === "payments"}
            icon={<CreditCard size={17} />}
            label="Payments"
            onClick={() => setView("payments")}
            count={payments.length}
          />
          <button className="nav-item disabled" title="Planned for the next implementation phase">
            <FileCheck2 size={17} />
            <span>Reconciliation</span>
            <small>SOON</small>
          </button>
          <button className="nav-item disabled" title="Planned for the next implementation phase">
            <Sparkles size={17} />
            <span>AI investigations</span>
            <small>SOON</small>
          </button>
          <button className="nav-item disabled" title="Planned for the next implementation phase">
            <Fingerprint size={17} />
            <span>Audit trail</span>
            <small>SOON</small>
          </button>

          <p className="nav-label nav-label-lower">OPERATIONS</p>
          <button className="nav-item disabled" title="Planned for the next implementation phase">
            <FileClock size={17} />
            <span>Event processing</span>
            <small>SOON</small>
          </button>
        </nav>

        <div className="sidebar-bottom">
          <div className="help-card">
            <div className="help-icon">
              <CircleHelp size={17} />
            </div>
            <div>
              <strong>Need a hand?</strong>
              <span>View the operator guide</span>
            </div>
            <ChevronRight size={15} />
          </div>
          <div className="profile-row">
            <div className="avatar">OP</div>
            <div className="profile-copy">
              <strong>Operations user</strong>
              <span>Ledger operator</span>
            </div>
            <button className="icon-button" aria-label="Profile options">
              <ChevronDown size={16} />
            </button>
          </div>
        </div>
      </aside>

      <main className="main-panel">
        <header className="topbar">
          <div className="breadcrumbs">
            <span>Workspace</span>
            <ChevronRight size={14} />
            <strong>{viewLabel(view)}</strong>
          </div>
          <div className="topbar-actions">
            <div className="environment-pill">
              <span className="environment-dot" /> LOCAL ENVIRONMENT
            </div>
            <button className="icon-button notification-button" aria-label="Notifications">
              <Bell size={18} />
              <i />
            </button>
            <div className="topbar-divider" />
            <div className="operator-chip">
              <div className="avatar avatar-small">OP</div>
              <span>Operator</span>
              <ChevronDown size={14} />
            </div>
          </div>
        </header>

        <div className="content-wrap">
          <div className="page-heading">
            <div>
              <div className="eyebrow">
                <span className="eyebrow-line" /> FINANCIAL CONTROL CENTER
              </div>
              <h1>
                {view === "overview"
                  ? "Ledger operations"
                  : view === "ledger"
                    ? "Ledger explorer"
                    : view === "accounts"
                      ? "Account directory"
                      : "Payment operations"}
              </h1>
              <p>
                {view === "overview"
                  ? "A clear view of posted journals, balances, and account activity."
                  : view === "ledger"
                    ? "Review immutable journal entries and trace each posting to its source."
                    : view === "accounts"
                      ? "Review account types, normal balances, and current positions."
                      : "Track signed provider events, payment lifecycles, and ledger posting status."}
              </p>
            </div>
            <div className="heading-actions">
              <label className="currency-select-wrap" aria-label="Currency filter">
                <span className="currency-symbol">◈</span>
                <select value={currency} onChange={(event) => setCurrency(event.target.value)}>
                  <option value="USD">USD</option>
                  <option value="EUR">EUR</option>
                  <option value="GBP">GBP</option>
                  <option value="INR">INR</option>
                </select>
                <ChevronDown size={14} />
              </label>
              <button
                className="button button-primary"
                onClick={() => (readyForJournal ? setModal("journal") : setModal("account"))}
              >
                <Plus size={17} /> {readyForJournal ? "New journal" : "Add first account"}
              </button>
            </div>
          </div>

          <div className="system-strip">
            <div className="system-live">
              <span className="pulse-dot" /> LEDGER ONLINE
            </div>
            <div className="system-separator" />
            <span>PostgreSQL source of truth</span>
            <span className="system-right">
              {refreshing ? "Syncing ledger…" : "Last synced just now"}
            </span>
            <button
              className={`icon-button refresh-button ${refreshing ? "spin" : ""}`}
              onClick={() => void refresh(true)}
              aria-label="Refresh ledger"
              title="Refresh ledger"
            >
              <RefreshCw size={15} />
            </button>
          </div>

          {error && (
            <div className="alert alert-error">
              <ShieldCheck size={17} />
              <span>{error}</span>
              <button onClick={() => setError(null)} aria-label="Dismiss error">
                <X size={15} />
              </button>
            </div>
          )}
          {notice && (
            <div className="toast">
              <span className="toast-check">
                <Check size={14} />
              </span>
              {notice}
            </div>
          )}

          {loading ? (
            <LoadingState />
          ) : error &&
            accounts.length === 0 &&
            transactions.length === 0 &&
            payments.length === 0 ? (
            <EmptyConnection onRetry={() => void refresh()} />
          ) : (
            <>
              {view === "payments" ? (
                <section className="metric-grid" aria-label="Payment summary">
                  <MetricCard
                    icon={<CreditCard size={17} />}
                    label="Payments in view"
                    value={payments.length.toString()}
                    hint="Most recent 100"
                    accent="mint"
                  />
                  <MetricCard
                    icon={<ArrowDownLeft size={17} />}
                    label="Captured value"
                    value={formatMoney(
                      addDecimals(paymentsInCurrency.map((payment) => payment.captured_amount)),
                      currency,
                    )}
                    hint={`${currency} across providers`}
                    accent="blue"
                  />
                  <MetricCard
                    icon={<Activity size={17} />}
                    label="Events awaiting attention"
                    value={paymentEvents
                      .filter((event) => event.status !== "processed")
                      .length.toString()}
                    hint="Received, retrying, or dead-lettered"
                    accent="amber"
                  />
                  <MetricCard
                    icon={<BadgeCheck size={17} />}
                    label="Processed events"
                    value={paymentEvents
                      .filter((event) => event.status === "processed")
                      .length.toString()}
                    hint="Recent event history"
                    accent="violet"
                  />
                </section>
              ) : (
                <section className="metric-grid" aria-label="Ledger summary">
                  <MetricCard
                    icon={<BookOpen size={17} />}
                    label="Posted journals"
                    value={transactions.length.toString()}
                    hint="Most recent 100"
                    accent="mint"
                  />
                  <MetricCard
                    icon={<ArrowDownLeft size={17} />}
                    label="Debits in view"
                    value={formatMoney(debitVolume, currency)}
                    hint="Selected currency · recent activity"
                    accent="blue"
                  />
                  <MetricCard
                    icon={<ArrowUpRight size={17} />}
                    label="Credits in view"
                    value={formatMoney(creditVolume, currency)}
                    hint="Must equal total debits"
                    accent="violet"
                  />
                  <MetricCard
                    icon={<Wallet size={17} />}
                    label="Active accounts"
                    value={activeAccounts.length.toString()}
                    hint={`${currency} account directory`}
                    accent="amber"
                  />
                </section>
              )}

              {view === "overview" && (
                <Overview
                  accounts={activeAccounts}
                  transactions={transactions}
                  onOpenTransaction={setActiveTransaction}
                  onNavigate={setView}
                  onAddAccount={() => setModal("account")}
                />
              )}
              {view === "ledger" && (
                <LedgerView
                  transactions={filteredTransactions}
                  search={search}
                  onSearch={setSearch}
                  onOpenTransaction={setActiveTransaction}
                />
              )}
              {view === "accounts" && (
                <AccountsView accounts={activeAccounts} onAddAccount={() => setModal("account")} />
              )}
              {view === "payments" && (
                <PaymentsView
                  payments={payments}
                  events={paymentEvents}
                  onRetry={(eventId) =>
                    operationsKey
                      ? void retryPaymentEvent(eventId, operationsKey).catch(() => {})
                      : setRetryEventId(eventId)
                  }
                />
              )}
            </>
          )}

          <footer className="page-footer">
            <span>
              <ShieldCheck size={14} /> Double-entry controls active
            </span>
            <span>RECONAI LEDGER · PHASE 02</span>
          </footer>
        </div>
      </main>

      {modal === "journal" && (
        <JournalModal
          accounts={activeAccounts}
          currency={currency}
          onClose={() => setModal(null)}
          onSubmit={handleJournal}
        />
      )}
      {modal === "account" && (
        <AccountModal currency={currency} onClose={() => setModal(null)} onSubmit={handleAccount} />
      )}
      {activeTransaction && (
        <TransactionDrawer
          transaction={activeTransaction}
          accounts={accounts}
          onClose={() => setActiveTransaction(null)}
          onReverse={() => void handleReverse(activeTransaction)}
        />
      )}
      {retryEventId && (
        <OperationsKeyModal
          onClose={() => setRetryEventId(null)}
          onSubmit={(key) => retryPaymentEvent(retryEventId, key)}
        />
      )}
    </div>
  );
}

function viewLabel(view: View) {
  return view === "overview"
    ? "Overview"
    : view === "ledger"
      ? "Ledger"
      : view === "accounts"
        ? "Accounts"
        : "Payments";
}

function NavButton({
  active,
  icon,
  label,
  onClick,
  count,
}: {
  active: boolean;
  icon: React.ReactNode;
  label: string;
  onClick: () => void;
  count?: number;
}) {
  return (
    <button className={`nav-item ${active ? "active" : ""}`} onClick={onClick}>
      {icon}
      <span>{label}</span>
      {count !== undefined && <small className="nav-count">{count}</small>}
    </button>
  );
}

function MetricCard({
  icon,
  label,
  value,
  hint,
  accent,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  hint: string;
  accent: string;
}) {
  return (
    <article className="metric-card">
      <div className="metric-top">
        <span className={`metric-icon ${accent}`}>{icon}</span>
        <span className="metric-period">CURRENT VIEW</span>
      </div>
      <p>{label}</p>
      <strong className="metric-value">{value}</strong>
      <div className="metric-hint">
        <span className="metric-hint-dot" />
        {hint}
      </div>
    </article>
  );
}

function Overview({
  accounts,
  transactions,
  onOpenTransaction,
  onNavigate,
  onAddAccount,
}: {
  accounts: Account[];
  transactions: Transaction[];
  onOpenTransaction: (transaction: Transaction) => void;
  onNavigate: (view: View) => void;
  onAddAccount: () => void;
}) {
  const recent = transactions.slice(0, 6);
  return (
    <section className="overview-grid">
      <div className="panel activity-panel">
        <div className="panel-header">
          <div>
            <div className="section-kicker">POSTING JOURNAL</div>
            <h2>Recent activity</h2>
          </div>
          <button className="text-button" onClick={() => onNavigate("ledger")}>
            View ledger <ChevronRight size={15} />
          </button>
        </div>
        {recent.length ? (
          <TransactionTable transactions={recent} onOpen={onOpenTransaction} compact />
        ) : (
          <EmptyTable
            title="No posted journals yet"
            detail="Post a balanced journal to start building your ledger."
          />
        )}
      </div>

      <div className="panel account-panel">
        <div className="panel-header">
          <div>
            <div className="section-kicker">CHART OF ACCOUNTS</div>
            <h2>Account positions</h2>
          </div>
          <button
            className="icon-button panel-more"
            onClick={() => onNavigate("accounts")}
            aria-label="View all accounts"
          >
            <ChevronRight size={17} />
          </button>
        </div>
        {accounts.length ? (
          <div className="account-list">
            {accounts.slice(0, 6).map((account) => (
              <AccountPosition key={account.id} account={account} />
            ))}
          </div>
        ) : (
          <div className="empty-account">
            <div className="empty-icon">
              <Wallet size={20} />
            </div>
            <strong>No ledger accounts</strong>
            <span>Create accounts before posting journals.</span>
            <button className="button button-secondary" onClick={onAddAccount}>
              <Plus size={15} /> Create account
            </button>
          </div>
        )}
        {accounts.length > 6 && (
          <button className="account-list-footer" onClick={() => onNavigate("accounts")}>
            View all {accounts.length} accounts <ChevronRight size={14} />
          </button>
        )}
      </div>

      <div className="panel invariant-panel">
        <div className="invariant-symbol">
          <BadgeCheck size={18} />
        </div>
        <div className="invariant-copy">
          <strong>Ledger controls are active</strong>
          <span>
            Every posted journal is balanced, immutable, and traceable to its source reference.
          </span>
        </div>
        <div className="invariant-meta">
          <span>
            <Check size={12} /> Balanced posting
          </span>
          <span>
            <Check size={12} /> Idempotent sources
          </span>
          <span>
            <Check size={12} /> Compensating reversals
          </span>
        </div>
        <div className="invariant-art">
          <div />
          <div />
          <div />
          <div />
          <div />
          <div />
          <div />
          <div />
          <div />
          <div />
          <div />
          <div />
        </div>
      </div>
    </section>
  );
}

function AccountPosition({ account }: { account: Account }) {
  const positive = !account.balance.startsWith("-");
  return (
    <div className="account-position">
      <div className={`account-type-icon ${account.account_type}`}>
        <AccountIcon type={account.account_type} />
      </div>
      <div className="account-position-copy">
        <strong>{account.name}</strong>
        <span>
          {account.code} <i /> {accountTypeLabel[account.account_type]}
        </span>
      </div>
      <div className={`account-position-amount ${positive ? "positive" : "negative"}`}>
        {formatMoney(account.balance, account.currency)}
      </div>
    </div>
  );
}

function AccountIcon({ type }: { type: AccountType }) {
  if (type === "asset") return <Banknote size={16} />;
  if (type === "liability") return <CreditCard size={16} />;
  if (type === "expense") return <ArrowUpRight size={16} />;
  if (type === "revenue") return <ArrowDownLeft size={16} />;
  return <ArrowLeftRight size={16} />;
}

function LedgerView({
  transactions,
  search,
  onSearch,
  onOpenTransaction,
}: {
  transactions: Transaction[];
  search: string;
  onSearch: (value: string) => void;
  onOpenTransaction: (transaction: Transaction) => void;
}) {
  return (
    <section className="panel ledger-panel">
      <div className="panel-header ledger-header">
        <div>
          <div className="section-kicker">IMMUTABLE JOURNAL</div>
          <h2>
            Ledger transactions <span className="header-count">{transactions.length}</span>
          </h2>
        </div>
        <label className="search-field">
          <Search size={16} />
          <input
            value={search}
            onChange={(event) => onSearch(event.target.value)}
            placeholder="Search ID, source or description"
          />
        </label>
      </div>
      {transactions.length ? (
        <TransactionTable transactions={transactions} onOpen={onOpenTransaction} />
      ) : (
        <EmptyTable
          title="No matching transactions"
          detail={search ? "Try a different search term." : "Posted journals will appear here."}
        />
      )}
    </section>
  );
}

function TransactionTable({
  transactions,
  onOpen,
  compact = false,
}: {
  transactions: Transaction[];
  onOpen: (transaction: Transaction) => void;
  compact?: boolean;
}) {
  return (
    <div className={`table-scroll ${compact ? "compact-table" : ""}`}>
      <table className="data-table">
        <thead>
          <tr>
            <th>TRANSACTION</th>
            <th>SOURCE REFERENCE</th>
            <th>POSTED AT</th>
            <th>AMOUNT</th>
            <th>STATUS</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {transactions.map((transaction) => {
            const total = addDecimals(
              transaction.entries
                .filter((entry) => entry.side === "debit")
                .map((entry) => entry.amount),
            );
            return (
              <tr
                key={transaction.id}
                onClick={() => onOpen(transaction)}
                tabIndex={0}
                onKeyDown={(event) => event.key === "Enter" && onOpen(transaction)}
              >
                <td>
                  <div className="transaction-title">
                    <span className="transaction-type-icon">
                      <Activity size={15} />
                    </span>
                    <div>
                      <strong>{transaction.description}</strong>
                      <span className="mono-id">{shortId(transaction.id)}</span>
                    </div>
                  </div>
                </td>
                <td>
                  <div className="source-cell">
                    <span>{transaction.source_type || "manual"}</span>
                    <small>
                      {transaction.source_reference
                        ? shortId(transaction.source_reference)
                        : "No source reference"}
                    </small>
                  </div>
                </td>
                <td>
                  <span className="date-cell">{humanDate(transaction.posted_at)}</span>
                </td>
                <td>
                  <strong className="amount-cell">
                    {formatMoney(total, transaction.currency)}
                  </strong>
                </td>
                <td>
                  <span className="status-badge">
                    <i /> Posted
                  </span>
                </td>
                <td>
                  <ChevronRight size={16} className="row-chevron" />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {compact && (
        <div className="table-footnote">
          <span>
            <span className="table-foot-dot" /> Entries are immutable after posting
          </span>
          <span>{transactions.length} records</span>
        </div>
      )}
    </div>
  );
}

function AccountsView({
  accounts,
  onAddAccount,
}: {
  accounts: Account[];
  onAddAccount: () => void;
}) {
  return (
    <section className="panel ledger-panel">
      <div className="panel-header">
        <div>
          <div className="section-kicker">CHART OF ACCOUNTS</div>
          <h2>
            Account directory <span className="header-count">{accounts.length}</span>
          </h2>
        </div>
        <button className="button button-secondary" onClick={onAddAccount}>
          <Plus size={16} /> New account
        </button>
      </div>
      {accounts.length ? (
        <div className="table-scroll">
          <table className="data-table account-table">
            <thead>
              <tr>
                <th>ACCOUNT</th>
                <th>TYPE</th>
                <th>CURRENCY</th>
                <th>NORMAL BALANCE</th>
                <th>DEBITS</th>
                <th>CREDITS</th>
                <th>POSITION</th>
              </tr>
            </thead>
            <tbody>
              {accounts.map((account) => (
                <tr key={account.id} className="account-row">
                  <td>
                    <div className="transaction-title">
                      <span className={`account-type-icon ${account.account_type}`}>
                        <AccountIcon type={account.account_type} />
                      </span>
                      <div>
                        <strong>{account.name}</strong>
                        <span className="mono-id">
                          {account.code} · {shortId(account.id)}
                        </span>
                      </div>
                    </div>
                  </td>
                  <td>
                    <span className="type-badge">{accountTypeLabel[account.account_type]}</span>
                  </td>
                  <td>
                    <span className="currency-cell">{account.currency}</span>
                  </td>
                  <td>
                    <span className="normal-balance">
                      <i className={account.normal_balance} /> {account.normal_balance}
                    </span>
                  </td>
                  <td className="table-money">
                    {formatMoney(account.debit_total, account.currency)}
                  </td>
                  <td className="table-money">
                    {formatMoney(account.credit_total, account.currency)}
                  </td>
                  <td>
                    <strong
                      className={`amount-cell ${account.balance.startsWith("-") ? "negative" : "positive"}`}
                    >
                      {formatMoney(account.balance, account.currency)}
                    </strong>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyTable
          title="No accounts for this currency"
          detail="Create a ledger account to begin posting."
        />
      )}
    </section>
  );
}

function PaymentsView({
  payments,
  events,
  onRetry,
}: {
  payments: Payment[];
  events: PaymentEvent[];
  onRetry: (eventId: string) => void;
}) {
  return (
    <section className="payments-layout">
      <div className="panel ledger-panel">
        <div className="panel-header">
          <div>
            <div className="section-kicker">PROVIDER LIFECYCLE</div>
            <h2>
              Payments <span className="header-count">{payments.length}</span>
            </h2>
          </div>
        </div>
        {payments.length ? (
          <div className="table-scroll">
            <table className="data-table payment-table">
              <thead>
                <tr>
                  <th>PAYMENT</th>
                  <th>PROVIDER</th>
                  <th>AMOUNT</th>
                  <th>CAPTURED</th>
                  <th>REFUNDED</th>
                  <th>STATUS</th>
                </tr>
              </thead>
              <tbody>
                {payments.map((payment) => (
                  <tr key={payment.id} className="account-row">
                    <td>
                      <div className="transaction-title">
                        <span className="transaction-type-icon">
                          <CreditCard size={14} />
                        </span>
                        <div>
                          <strong>{payment.provider_payment_id}</strong>
                          <span className="mono-id">{shortId(payment.id)}</span>
                        </div>
                      </div>
                    </td>
                    <td>
                      <span className="type-badge">{payment.provider}</span>
                    </td>
                    <td>
                      <strong className="amount-cell">
                        {formatMoney(payment.amount, payment.currency)}
                      </strong>
                    </td>
                    <td className="table-money">
                      {formatMoney(payment.captured_amount, payment.currency)}
                    </td>
                    <td className="table-money">
                      {formatMoney(payment.refunded_amount, payment.currency)}
                    </td>
                    <td>
                      <span className={`event-status ${payment.status}`}>
                        <i />
                        {payment.status.replace(/_/g, " ")}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyTable
            title="No payment events yet"
            detail="Verified provider webhooks will create payment records here."
          />
        )}
      </div>

      <div className="panel ledger-panel event-panel">
        <div className="panel-header">
          <div>
            <div className="section-kicker">SIGNED WEBHOOK INBOX</div>
            <h2>
              Recent events <span className="header-count">{events.length}</span>
            </h2>
          </div>
        </div>
        {events.length ? (
          <div className="event-list">
            {events.map((event) => (
              <article className="event-row" key={event.id}>
                <span className={`event-marker ${event.status}`}>
                  <Activity size={13} />
                </span>
                <div className="event-copy">
                  <div className="event-title">
                    <strong>{event.event_type.replace("payment.", "")}</strong>
                    <span className={`event-status ${event.status}`}>
                      <i />
                      {event.status.replace(/_/g, " ")}
                    </span>
                  </div>
                  <span className="event-meta">
                    {event.provider} · {shortId(event.payment_id)} · {humanDate(event.received_at)}
                  </span>
                  {event.last_error && (
                    <span className="event-error" title={event.last_error}>
                      {event.last_error}
                    </span>
                  )}
                </div>
                <div className="event-amount">
                  {formatMoney(
                    event.amount,
                    payments.find((payment) => payment.id === event.payment_id)?.currency ||
                      currencyFallback(payments),
                  )}
                  <small>
                    {event.attempts} attempts · {event.manual_retries} manual retries
                  </small>
                  {event.status === "dead_letter" && (
                    <button className="event-retry-button" onClick={() => onRetry(event.id)}>
                      <RefreshCw size={11} /> Retry
                    </button>
                  )}
                </div>
              </article>
            ))}
          </div>
        ) : (
          <EmptyTable
            title="Webhook inbox is clear"
            detail="Provider events will appear once signed deliveries arrive."
          />
        )}
      </div>
    </section>
  );
}

function OperationsKeyModal({
  onClose,
  onSubmit,
}: {
  onClose: () => void;
  onSubmit: (key: string) => Promise<void>;
}) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setBusy(true);
    setLocalError(null);
    try {
      await onSubmit(key);
      onClose();
    } catch (reason) {
      setLocalError(reason instanceof Error ? reason.message : "Retry failed.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <ModalFrame
      title="Retry dead-letter event"
      eyebrow="OPERATIONS AUTHORIZATION"
      onClose={onClose}
    >
      <form className="modal-form" onSubmit={submit}>
        <p className="form-intro-copy">
          Enter the operations key to requeue this payment event. The worker will retry it using the
          existing idempotency protections.
        </p>
        <label className="form-field">
          Operations key
          <input
            type="password"
            autoComplete="current-password"
            value={key}
            onChange={(event) => setKey(event.target.value)}
            required
          />
        </label>
        {localError && (
          <div className="alert alert-error">
            <span>{localError}</span>
          </div>
        )}
        <div className="modal-actions">
          <button type="button" className="button button-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="button button-primary" disabled={busy || !key}>
            {busy ? "Requeuing…" : "Authorize retry"}
          </button>
        </div>
      </form>
    </ModalFrame>
  );
}

function currencyFallback(payments: Payment[]) {
  return payments[0]?.currency || "USD";
}

function EmptyTable({ title, detail }: { title: string; detail: string }) {
  return (
    <div className="empty-table">
      <div className="empty-icon">
        <BookOpen size={19} />
      </div>
      <strong>{title}</strong>
      <span>{detail}</span>
    </div>
  );
}

function LoadingState() {
  return (
    <div className="loading-state">
      <LoaderCircle size={24} className="spin" />
      <span>Loading ledger records…</span>
    </div>
  );
}

function EmptyConnection({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="connection-state">
      <div className="connection-icon">
        <Activity size={24} />
      </div>
      <h2>Ledger data is unavailable</h2>
      <p>ReconAI could not load the current account and journal records.</p>
      <button className="button button-primary" onClick={onRetry}>
        <RefreshCw size={15} /> Retry connection
      </button>
    </div>
  );
}

function ModalFrame({
  title,
  eyebrow,
  onClose,
  children,
  wide = false,
}: {
  title: string;
  eyebrow: string;
  onClose: () => void;
  children: React.ReactNode;
  wide?: boolean;
}) {
  return (
    <div
      className="overlay"
      onMouseDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <section
        className={`modal-card ${wide ? "modal-wide" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="modal-heading">
          <div>
            <div className="section-kicker">{eyebrow}</div>
            <h2>{title}</h2>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Close">
            <X size={18} />
          </button>
        </div>
        {children}
      </section>
    </div>
  );
}

function JournalModal({
  accounts,
  currency,
  onClose,
  onSubmit,
}: {
  accounts: Account[];
  currency: string;
  onClose: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
}) {
  const defaults = accounts.slice(0, 2);
  return (
    <ModalFrame title="Post a journal" eyebrow="DOUBLE-ENTRY POSTING" onClose={onClose} wide>
      <form className="modal-form" onSubmit={onSubmit}>
        <div className="form-intro">
          <div className="form-intro-icon">
            <BookOpen size={18} />
          </div>
          <p>
            Every journal must balance. ReconAI records this posting atomically and locks its
            entries after commit.
          </p>
          <span className="currency-chip">{currency}</span>
        </div>
        <label className="form-field">
          <span>Description</span>
          <input
            name="description"
            placeholder="e.g. Gateway capture settlement"
            required
            maxLength={500}
            autoFocus
          />
        </label>
        <label className="form-field">
          <span>Source reference</span>
          <input
            name="source_reference"
            defaultValue={`ops-${crypto.randomUUID()}`}
            required
            maxLength={160}
          />
          <small>Used as the idempotency reference for this posting.</small>
        </label>
        <div className="entry-composer">
          <div className="entry-composer-heading">
            <span>JOURNAL LINES</span>
            <span>{currency}</span>
          </div>
          <div className="entry-line debit-line">
            <div className="entry-side-label">
              <ArrowDownLeft size={15} /> DEBIT
            </div>
            <select name="debit_account" required defaultValue={defaults[0]?.id}>
              <option value="" disabled>
                Select account
              </option>
              {accounts.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.code} — {account.name}
                </option>
              ))}
            </select>
            <input
              className="entry-amount-input"
              name="amount"
              type="text"
              inputMode="decimal"
              pattern="[0-9]+([.][0-9]{1,8})?"
              placeholder="0.00"
              required
            />
          </div>
          <div className="entry-line credit-line">
            <div className="entry-side-label">
              <ArrowUpRight size={15} /> CREDIT
            </div>
            <select name="credit_account" required defaultValue={defaults[1]?.id}>
              <option value="" disabled>
                Select account
              </option>
              {accounts.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.code} — {account.name}
                </option>
              ))}
            </select>
            <input
              className="entry-amount-input"
              name="credit_amount_display"
              type="text"
              value="Same amount"
              readOnly
              aria-label="Credit amount equals debit amount"
            />
          </div>
          <div className="balance-confirm">
            <span>
              <Check size={13} /> Debits equal credits
            </span>
            <small>One currency per journal</small>
          </div>
        </div>
        <div className="modal-actions">
          <button type="button" className="button button-quiet" onClick={onClose}>
            Cancel
          </button>
          <button className="button button-primary" type="submit">
            <ShieldCheck size={16} /> Post journal
          </button>
        </div>
      </form>
    </ModalFrame>
  );
}

function AccountModal({
  currency,
  onClose,
  onSubmit,
}: {
  currency: string;
  onClose: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
}) {
  return (
    <ModalFrame title="Create ledger account" eyebrow="CHART OF ACCOUNTS" onClose={onClose}>
      <form className="modal-form" onSubmit={onSubmit}>
        <div className="form-intro">
          <div className="form-intro-icon">
            <Wallet size={18} />
          </div>
          <p>
            Accounts define where each debit or credit is recorded. Posted entries are permanent.
          </p>
          <span className="currency-chip">{currency}</span>
        </div>
        <label className="form-field">
          <span>Account code</span>
          <input name="code" placeholder="e.g. 1010" required maxLength={64} autoFocus />
        </label>
        <label className="form-field">
          <span>Account name</span>
          <input name="name" placeholder="e.g. Operating cash" required maxLength={160} />
        </label>
        <label className="form-field">
          <span>Account type</span>
          <select name="account_type" defaultValue="asset">
            <option value="asset">Asset</option>
            <option value="liability">Liability</option>
            <option value="equity">Equity</option>
            <option value="revenue">Revenue</option>
            <option value="expense">Expense</option>
            <option value="clearing">Clearing</option>
          </select>
          <small>Normal balance follows the account type.</small>
        </label>
        <div className="modal-actions">
          <button type="button" className="button button-quiet" onClick={onClose}>
            Cancel
          </button>
          <button className="button button-primary" type="submit">
            <Plus size={16} /> Create account
          </button>
        </div>
      </form>
    </ModalFrame>
  );
}

function TransactionDrawer({
  transaction,
  accounts,
  onClose,
  onReverse,
}: {
  transaction: Transaction;
  accounts: Account[];
  onClose: () => void;
  onReverse: () => void;
}) {
  const accountById = new Map(accounts.map((account) => [account.id, account]));
  const debitTotal = addDecimals(
    transaction.entries.filter((entry) => entry.side === "debit").map((entry) => entry.amount),
  );
  const creditTotal = addDecimals(
    transaction.entries.filter((entry) => entry.side === "credit").map((entry) => entry.amount),
  );
  return (
    <div
      className="overlay drawer-overlay"
      onMouseDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <aside
        className="detail-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Transaction details"
      >
        <div className="drawer-header">
          <div>
            <div className="section-kicker">LEDGER RECORD</div>
            <h2>Transaction details</h2>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Close">
            <X size={18} />
          </button>
        </div>
        <div className="drawer-scroll">
          <div className="detail-status-row">
            <span className="status-badge">
              <i /> Posted
            </span>
            <span className="detail-type">
              <Clock3 size={14} /> {humanDate(transaction.posted_at)}
            </span>
          </div>
          <h3 className="detail-description">{transaction.description}</h3>
          <div className="detail-id">
            <Fingerprint size={15} />
            <span>{transaction.id}</span>
            <button
              onClick={() => void navigator.clipboard?.writeText(transaction.id)}
              title="Copy transaction ID"
            >
              <Check size={13} />
            </button>
          </div>
          <div className="detail-grid">
            <DetailField label="CURRENCY" value={transaction.currency} />
            <DetailField label="SOURCE TYPE" value={transaction.source_type || "Manual"} />
            <DetailField label="SOURCE REFERENCE" value={transaction.source_reference || "—"} />
            <DetailField label="CREATED AT" value={humanDate(transaction.created_at)} />
          </div>
          {transaction.reversal_of_id && (
            <div className="reversal-reference">
              <ArrowLeftRight size={15} />
              <span>
                Compensates transaction <b>{shortId(transaction.reversal_of_id)}</b>
              </span>
            </div>
          )}
          <div className="detail-section-heading">
            <div>
              <span className="section-kicker">ACCOUNTING</span>
              <h3>Journal lines</h3>
            </div>
            <span>{transaction.entries.length} lines</span>
          </div>
          <div className="detail-entries">
            {transaction.entries.map((entry) => {
              const account = accountById.get(entry.account_id);
              return (
                <div className="detail-entry" key={entry.id}>
                  <div className={`detail-entry-icon ${entry.side}`}>
                    <ArrowDownLeft size={15} />
                  </div>
                  <div className="detail-entry-copy">
                    <strong>{account?.name || "Ledger account"}</strong>
                    <span>
                      {account?.code || shortId(entry.account_id)}
                      {entry.memo ? ` · ${entry.memo}` : ""}
                    </span>
                  </div>
                  <div className={`detail-entry-amount ${entry.side}`}>
                    {formatMoney(entry.amount, transaction.currency)}
                    <small>{entry.side.toUpperCase()}</small>
                  </div>
                </div>
              );
            })}
            <div className="detail-total">
              <strong>Journal total</strong>
              <div>
                <span>DR {formatMoney(debitTotal, transaction.currency)}</span>
                <span>CR {formatMoney(creditTotal, transaction.currency)}</span>
              </div>
            </div>
          </div>
          <div className="immutable-note">
            <ShieldCheck size={16} />
            <div>
              <strong>Immutable after posting</strong>
              <span>
                Corrections are made with a compensating journal. The original record cannot be
                changed.
              </span>
            </div>
          </div>
        </div>
        <div className="drawer-actions">
          <button className="button button-quiet" onClick={onClose}>
            Close
          </button>
          {!transaction.reversal_of_id && (
            <button className="button button-danger" onClick={onReverse}>
              <ArrowLeftRight size={15} /> Post reversal
            </button>
          )}
        </div>
      </aside>
    </div>
  );
}

function DetailField({ label, value }: { label: string; value: string }) {
  return (
    <div className="detail-field">
      <span>{label}</span>
      <strong title={value}>{value}</strong>
    </div>
  );
}

export default App;
