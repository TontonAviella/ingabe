import { toast } from 'sonner';

/** Puts a text on the clipboard and says so; a browser may refuse, and then the text can still be marked and copied by hand. */
export async function copyText(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast.success(`${what} copied`);
  } catch {
    toast.error('Could not copy here: select the text and copy it');
  }
}
