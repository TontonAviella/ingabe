import { fetchMaybeAuth } from '@mundi/ee';
import { FileText, Loader2, Upload } from 'lucide-react';
import React, { useRef, useState } from 'react';
import { toast } from 'sonner';
import { Trouble } from '@/components/Trouble';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { ServerError, serverError } from '@/lib/serverError';

const ALLOWED_EXTENSIONS = ['.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.md', '.csv'];
const KINDS = 'PDF, Word, Excel, PowerPoint, text or CSV';
const MAX_FILE_SIZE = 50 * 1024 * 1024; // 50 MB
const ACCEPT_STRING = ALLOWED_EXTENSIONS.join(',');

function validateFile(f: File): string | null {
  const parts = f.name.split('.');
  if (parts.length < 2 || !parts[parts.length - 1]) {
    return `Ingabe cannot tell what kind of file this is. Choose a ${KINDS} file.`;
  }
  const ext = `.${parts.pop()!.toLowerCase()}`;
  if (!ALLOWED_EXTENSIONS.includes(ext)) {
    return `Sage cannot read ${ext} files. Choose a ${KINDS} file.`;
  }
  if (f.size > MAX_FILE_SIZE) {
    return `This file is ${(f.size / 1024 / 1024).toFixed(1)} MB; the most Sage can take is 50 MB.`;
  }
  if (f.size === 0) {
    return 'This file is empty.';
  }
  return null;
}

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

interface UploadDocumentProps {
  isOpen: boolean;
  onClose: () => void;
  projectId?: string;
}

const UploadDocument: React.FC<UploadDocumentProps> = ({ isOpen, onClose, projectId }) => {
  const [file, setFile] = useState<File | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const fileInputRef = useRef<HTMLInputElement>(null);
  const attempt = useRef(0); // counts sendings and closings: the answer to an older one changes nothing on this screen

  const handleClose = () => {
    attempt.current++;
    setFile(null);
    setError('');
    setLoading(false);
    onClose();
  };

  const handleFileSelect = (f: File) => {
    setError('');
    const validationError = validateFile(f);
    if (validationError) {
      setError(validationError);
      setFile(null);
      return;
    }
    setFile(f);
  };

  const handleUpload = async () => {
    if (!file || !projectId) return;
    setLoading(true);
    setError('');
    const mine = ++attempt.current;
    const stillHere = () => attempt.current === mine;

    try {
      const formData = new FormData();
      formData.append('file', file);

      const response = await fetchMaybeAuth(`/api/projects/${projectId}/upload-document`, {
        method: 'POST',
        body: formData,
        signal: AbortSignal.timeout(10 * 60 * 1000), // 50 MB from a field, and its reading: not the usual 30 s
      });

      if (!response.ok) throw await serverError(response);

      const result = await response.json();
      toast.success(`Sage can use “${result.title}” now.`);
      if (stillHere()) handleClose();
    } catch (err) {
      const why = err instanceof ServerError ? err.message : 'The document could not be added. Try again in a moment.';
      if (stillHere()) setError(why);
      else toast.error(`${file.name}: ${why}`);
    } finally {
      if (stillHere()) setLoading(false);
    }
  };

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && handleClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Add a document for Sage</DialogTitle>
          <DialogDescription>Sage can then search it and use what it says in its answers.</DialogDescription>
        </DialogHeader>

        <div
          className="border-2 border-dashed rounded-lg p-6 text-center cursor-pointer transition-colors hover:border-caramel hover:bg-caramel/5"
          role="button"
          tabIndex={0}
          onClick={() => fileInputRef.current?.click()}
          onKeyDown={(e) => {
            if (e.key !== 'Enter' && e.key !== ' ') return;
            e.preventDefault(); // Space would scroll the page
            fileInputRef.current?.click();
          }}
          onDrop={(e) => {
            e.preventDefault();
            const dropped = e.dataTransfer.files[0];
            if (dropped) handleFileSelect(dropped);
          }}
          onDragOver={(e) => e.preventDefault()}
        >
          <input
            ref={fileInputRef}
            type="file"
            accept={ACCEPT_STRING}
            onChange={(e) => {
              const selected = e.target.files?.[0];
              if (selected) handleFileSelect(selected);
            }}
            className="hidden"
          />
          {file ? (
            <div className="flex items-center justify-center gap-2">
              <FileText className="h-5 w-5 text-caramel" />
              <div className="text-left">
                <p className="text-sm font-medium truncate max-w-[280px]">{file.name}</p>
                <p className="text-xs text-muted-foreground">{formatSize(file.size)}</p>
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              <Upload className="h-8 w-8 mx-auto text-muted-foreground" />
              <p className="text-sm text-muted-foreground">Choose a file, or drop it here</p>
              <p className="text-xs text-muted-foreground">{KINDS}, up to 50 MB</p>
            </div>
          )}
        </div>

        {error && <Trouble>{error}</Trouble>}

        <DialogFooter>
          <Button variant="ghost" onClick={handleClose} disabled={loading}>
            Cancel
          </Button>
          <Button onClick={handleUpload} disabled={!file || loading || !projectId}>
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                Adding…
              </>
            ) : (
              'Add'
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

export default UploadDocument;
