// newapi-data creates and restores checked, byte-preserving local data backups.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"

	"newapi-manager/internal/migration"
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	os.Exit(run(ctx, os.Args[1:], os.Stdout, os.Stderr))
}

func run(ctx context.Context, args []string, out, stderr io.Writer) int {
	if len(args) == 0 {
		usage(stderr)
		return 2
	}
	command := args[0]
	if command != "backup" && command != "restore" && command != "verify" {
		usage(stderr)
		return 2
	}
	flags := flag.NewFlagSet("newapi-data "+command, flag.ContinueOnError)
	flags.SetOutput(stderr)
	source := flags.String("source", "", "explicit source data/backup directory")
	target := flags.String("target", "", "new, nonexistent destination directory (backup/restore only)")
	if err := flags.Parse(args[1:]); err != nil {
		return 2
	}
	if *source == "" || flags.NArg() != 0 || (command != "verify" && *target == "") || (command == "verify" && *target != "") {
		usage(stderr)
		return 2
	}
	var summary migration.Summary
	var err error
	switch command {
	case "backup":
		summary, err = migration.Backup(ctx, *source, *target)
	case "restore":
		summary, err = migration.Restore(ctx, *source, *target)
	case "verify":
		summary, err = migration.Verify(ctx, *source)
	}
	if err != nil {
		fmt.Fprintf(stderr, "%s failed: %v\n", command, err)
		return 1
	}
	if err := json.NewEncoder(out).Encode(summary); err != nil {
		fmt.Fprintln(stderr, "cannot write command summary")
		return 1
	}
	return 0
}
func usage(w io.Writer) {
	fmt.Fprintln(w, "Usage: newapi-data backup --source DATA --target NEW_BACKUP\n       newapi-data verify --source BACKUP\n       newapi-data restore --source BACKUP --target NEW_DATA\nTargets must not exist and cannot contain or be inside the source. Stop older Python processes that do not use the data-directory lock.")
}
