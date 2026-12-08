package checkin

import (
	"context"
	"errors"
	"fmt"
	"log"
	"strings"
	"time"

	"newapi-manager/internal/model"
	"newapi-manager/internal/notify"
)

var defaultRetryDelays = [3]time.Duration{time.Minute, 3 * time.Minute, 5 * time.Minute}

type Failure struct {
	Site    string
	Account string
}

// SetFailureNotifier is called before the daily jobs start.
func (s *Service) SetFailureNotifier(notifier notify.Notifier) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.notifier = notifier
	s.notifyCtx, s.notifyStop = context.WithCancel(context.Background())
}

func (s *Service) alreadyChecked(siteID, name string) bool {
	s.mu.RLock()
	defer s.mu.RUnlock()
	accounts := s.states[siteID]["accounts"].(map[string]any)
	return isChecked(stringAny(accountRecord(accounts[name])["status"]))
}

func (s *Service) attempt(ctx context.Context, provider Provider, site model.Site, account model.Account, date string, automatic bool) (Result, bool) {
	for retries := 0; ; retries++ {
		if ctx.Err() != nil || s.today() != date || !s.matchesCurrentTarget(site, account) || s.alreadyChecked(site.ID, account.Name) {
			return Result{}, false
		}
		s.mu.Lock()
		st := s.states[site.ID]
		st["current"] = account.Name
		st["next_at"] = nil
		s.mu.Unlock()

		result, err := provider.Checkin(ctx, site, account)
		result = checkinResult(result, err)
		if s.today() != date || (ctx.Err() != nil && !isChecked(result.Status)) {
			return Result{}, false
		}
		if !automatic || result.Status != statusFailed {
			return result, false
		}
		if retries == len(s.retryDelays) {
			return result, true
		}

		delay := s.retryDelays[retries]
		message := fmt.Sprintf("%s 签到暂时失败，%d 分钟后第 %d 次重试", account.Name, int(delay.Minutes()), retries+1)
		if !s.waitForNext(ctx, site, delay, message) {
			return Result{}, false
		}
	}
}

func (s *Service) waitForNext(ctx context.Context, site model.Site, delay time.Duration, message string) bool {
	s.mu.Lock()
	st := s.states[site.ID]
	st["current"] = nil
	st["next_at"] = s.now().Add(delay).Format("2006-01-02 15:04:05")
	if message != "" {
		s.appendLogLocked(st, message)
	}
	_ = s.save(site, st)
	s.mu.Unlock()

	timer := time.NewTimer(delay)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return false
	case <-timer.C:
		return true
	}
}

func (s *Service) notifyAfterRuns(runs []<-chan []Failure) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.closed || s.notifier == nil || len(runs) == 0 {
		return
	}
	ctx, notifier := s.notifyCtx, s.notifier
	s.notifyTasks.Add(1)
	go func() {
		defer s.notifyTasks.Done()
		var failures []Failure
		for _, run := range runs {
			select {
			case <-ctx.Done():
				return
			case result := <-run:
				failures = append(failures, result...)
			}
		}
		if len(failures) > 0 && ctx.Err() == nil {
			var body strings.Builder
			fmt.Fprintf(&body, "共 %d 个账号重试 3 次后仍未签到。请打开签到页查看原因。\n", len(failures))
			for i, failure := range failures {
				fmt.Fprintf(&body, "%d. %s（%s）\n", i+1, failure.Site, failure.Account)
			}
			msg := notify.Message{Subject: "签到失败提醒", Body: body.String()}
			if err := notifier.Notify(ctx, msg); err != nil && !errors.Is(err, notify.ErrNotConfigured) && ctx.Err() == nil {
				log.Print("签到失败提醒没发出去，请检查通知设置")
			}
		}
	}()
}
