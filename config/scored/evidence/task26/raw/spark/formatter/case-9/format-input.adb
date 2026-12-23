package body Shared_Counter
  with SPARK_Mode
is
   Value : Integer := 0;
   procedure Increment is
   begin
      Value := Value + 1;
   end Increment;
end Shared_Counter;

