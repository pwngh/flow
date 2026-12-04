export declare const flow: {
  /** Returns the sealed Markdown block for passing or failing checks; rejects if proof could not be produced. */
  prReceipt(options: { repo: string }): Promise<string>;
};
