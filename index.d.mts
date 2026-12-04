export type PrReceiptVerdict =
  | { status: 'passed' | 'failed' | 'invalid' | 'missing'; head: string }
  | { status: 'stale'; head: string; receiptHead: string };

export declare const flow: {
  /** Returns the sealed Markdown block for passing or failing checks; rejects if proof could not be produced. */
  prReceipt(options: { repo: string }): Promise<string>;
  /** Verifies a PR body or a receipt block against a checkout (default: current directory). */
  verifyPrReceipt(options: { repo?: string; proof: string }): Promise<PrReceiptVerdict>;
};
