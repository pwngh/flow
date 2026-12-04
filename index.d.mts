export type PrReceiptVerdict =
  | { status: 'passed' | 'failed' | 'invalid' | 'missing'; head: string }
  | { status: 'stale'; head: string; receiptHead: string };

export declare const flow: {
  /** Returns the sealed Markdown block for passing or failing checks; rejects if proof could not be produced. */
  prReceipt(options: { repo: string }): Promise<string>;
  /** A GitHub PR URL supplies its own body. For a local checkout (default: cwd), pass the Markdown as proof. */
  verifyPrReceipt(options: { repo: string; proof?: string } | { repo?: string; proof: string }): Promise<PrReceiptVerdict>;
};
